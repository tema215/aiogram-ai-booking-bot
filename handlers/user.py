import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from services.ai_service import (
    AIServiceError,
    AIServiceNetworkError,
    AIServiceRateLimitError,
    get_ai_response,
    reset_history,
)

logger = logging.getLogger(__name__)

router = Router(name="user_router")


# ---------------------------------------------------------------------------
# Тексты ответов
# ---------------------------------------------------------------------------

WELCOME_TEXT = (
    "👋 Здравствуйте! Я — администратор компании.\n\n"
    "Расскажите, что вас беспокоит, и я подскажу стоимость услуги "
    "и помогу записаться. Напишите ваш вопрос."
)

NON_TEXT_REPLY = (
    "📝 Я работаю только с текстом. Пожалуйста, опишите ваш вопрос словами — "
    "я подскажу стоимость и помогу записаться."
)

VOICE_REPLY = (
    "🎤 Извините, я пока не умею распознавать голосовые сообщения. "
    "Напишите, пожалуйста, ваш вопрос текстом."
)

CONTACT_REPLY = (
    "📍 Спасибо! Но, пожалуйста, опишите вашу проблему словами — "
    "так я смогу помочь точнее."
)

ERR_NETWORK = (
    "⚠️ Не удалось связаться с сервисом. "
    "Проверьте соединение и попробуйте через минуту."
)
ERR_RATE_LIMIT = (
    "⚠️ Слишком много запросов. Подождите немного и повторите, пожалуйста."
)
ERR_SERVICE = (
    "⚠️ Сервис временно недоступен. Попробуйте, пожалуйста, чуть позже."
)
ERR_UNEXPECTED = (
    "⚠️ Произошла непредвиденная ошибка. "
    "Попробуйте ещё раз или напишите чуть позже."
)


# ---------------------------------------------------------------------------
# Фоновая задача: «печатает…» пока генерируется ответ
# ---------------------------------------------------------------------------

async def _keep_typing(bot: Bot, chat_id: int, interval: float = 4.0) -> None:
    """
    Поддерживает статус «печатает...» до отмены задачи.

    Telegram сбрасывает статус через ~5 секунд, поэтому пингуем каждые 4 с.
    После 3 подряд ошибок (например, чат удалён) — выходим, чтобы не спамить логи.
    """
    failures = 0
    try:
        while True:
            try:
                await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
                failures = 0
            except Exception:
                failures += 1
                if failures >= 3:
                    logger.debug("Typing indicator отключён для chat_id=%s", chat_id)
                    return
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        return


# ---------------------------------------------------------------------------
# Общая логика обработки текста
# ---------------------------------------------------------------------------

async def _process_text(message: Message) -> None:
    """Обрабатывает текст (из message.text или из message.caption)."""
    if not message.from_user or not message.bot:
        return

    text = (message.text or message.caption or "").strip()
    if not text:
        return

    user_id = message.from_user.id
    username = message.from_user.username

    typing_task = asyncio.create_task(_keep_typing(message.bot, message.chat.id))
    try:
        try:
            ai_response = await get_ai_response(
                user_id,
                text,
                bot=message.bot,
                username=username,
            )
        except AIServiceNetworkError:
            logger.warning("AI network error для user_id=%s", user_id)
            ai_response = ERR_NETWORK
        except AIServiceRateLimitError:
            logger.warning("AI rate limit для user_id=%s", user_id)
            ai_response = ERR_RATE_LIMIT
        except AIServiceError:
            logger.exception("AI service error для user_id=%s", user_id)
            ai_response = ERR_SERVICE
        except Exception:
            logger.exception("Неожиданная ошибка обработки для user_id=%s", user_id)
            ai_response = ERR_UNEXPECTED
    finally:
        typing_task.cancel()
        try:
            await typing_task
        except asyncio.CancelledError:
            pass

    try:
        await message.answer(ai_response)
    except Exception:
        logger.exception(
            "Не удалось отправить ответ пользователю (chat_id=%s)", message.chat.id
        )


# ---------------------------------------------------------------------------
# Команды
# ---------------------------------------------------------------------------

@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    logger.info("Start от user_id=%s", message.from_user.id if message.from_user else None)
    await message.answer(WELCOME_TEXT)


@router.message(Command("reset"))
async def cmd_reset(message: Message) -> None:
    if message.from_user:
        await reset_history(message.from_user.id)
    await message.answer("🧹 Контекст диалога сброшен. Можем начать заново.")


# ---------------------------------------------------------------------------
# Текстовые сообщения
# ---------------------------------------------------------------------------

@router.message(F.text)
async def handle_text(message: Message) -> None:
    await _process_text(message)


# ---------------------------------------------------------------------------
# Non-text сообщения
# ---------------------------------------------------------------------------

@router.message(F.photo)
async def handle_photo(message: Message) -> None:
    if message.caption:
        # Фото с подписью — обрабатываем подпись как текст.
        await _process_text(message)
    else:
        await message.answer(NON_TEXT_REPLY)


@router.message(F.sticker)
async def handle_sticker(message: Message) -> None:
    await message.answer(NON_TEXT_REPLY)


@router.message(F.voice)
async def handle_voice(message: Message) -> None:
    await message.answer(VOICE_REPLY)


@router.message(F.video_note)
async def handle_video_note(message: Message) -> None:
    await message.answer(NON_TEXT_REPLY)


@router.message(F.video)
@router.message(F.document)
@router.message(F.audio)
@router.message(F.animation)
async def handle_media(message: Message) -> None:
    if message.caption:
        await _process_text(message)
    else:
        await message.answer(NON_TEXT_REPLY)


@router.message(F.location)
@router.message(F.contact)
async def handle_location_contact(message: Message) -> None:
    await message.answer(CONTACT_REPLY)


# ---------------------------------------------------------------------------
# Фолбэк для всех прочих сообщений (опросы, dice, игры и т.п.)
# ---------------------------------------------------------------------------

@router.message()
async def handle_other(message: Message) -> None:
    await message.answer(NON_TEXT_REPLY)