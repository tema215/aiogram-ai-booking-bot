import asyncio
import html
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from config import settings
from services import db_service as db
from services.ai_service import (
    AIServiceError,
    AIServiceNetworkError,
    AIServiceRateLimitError,
    get_ai_response,
    reset_history,
)

logger = logging.getLogger(__name__)

router = Router(name="user_router")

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

AI_DISABLED_REPLY = (
    "⏸ ИИ-ассистент временно отключён администратором. "
    "Ваше сообщение передано менеджеру — скоро с вами свяжутся."
)

ERR_NETWORK = "⚠️ Не удалось связаться с сервисом. Проверьте соединение и попробуйте через минуту."
ERR_RATE_LIMIT = "⚠️ Слишком много запросов. Подождите немного и повторите, пожалуйста."
ERR_SERVICE = "⚠️ Сервис временно недоступен. Попробуйте, пожалуйста, чуть позже."
ERR_UNEXPECTED = "⚠️ Произошла непредвиденная ошибка. Попробуйте ещё раз или напишите чуть позже."


async def _keep_typing(bot: Bot, chat_id: int, interval: float = 4.0) -> None:
    failures = 0
    try:
        while True:
            try:
                await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
                failures = 0
            except Exception:
                failures += 1
                if failures >= 3:
                    return
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        return


async def _forward_to_admin(message: Message, text: str) -> None:
    if not settings.admin_chat_id or not message.bot or not message.from_user:
        return
    try:
        await message.bot.send_message(
            chat_id=settings.admin_chat_id,
            text=(
                "⏸ <b>ИИ выключен — входящее сообщение</b>\n"
                f"👤 @{html.escape(message.from_user.username or '—')} "
                f"(<code>{message.from_user.id}</code>)\n\n"
                f"{html.escape(text)}"
            ),
        )
    except Exception:
        logger.exception("Не удалось переслать сообщение админу")


async def _process_text(message: Message) -> None:
    if not message.from_user or not message.bot:
        return

    text = (message.text or message.caption or "").strip()
    if not text:
        return

    user_id = message.from_user.id
    username = message.from_user.username

    if not await db.get_ai_enabled():
        await db.add_message(user_id, username, "user", text)
        await message.answer(AI_DISABLED_REPLY)
        await _forward_to_admin(message, text)
        return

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
        logger.exception("Не удалось отправить ответ (chat_id=%s)", message.chat.id)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(WELCOME_TEXT)


@router.message(Command("reset"))
async def cmd_reset(message: Message) -> None:
    if message.from_user:
        await reset_history(message.from_user.id)
    await message.answer("🧹 Контекст диалога сброшен. Можем начать заново.")


@router.message(F.text)
async def handle_text(message: Message) -> None:
    await _process_text(message)


@router.message(F.photo)
async def handle_photo(message: Message) -> None:
    if message.caption:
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


@router.message()
async def handle_other(message: Message) -> None:
    await message.answer(NON_TEXT_REPLY)