"""
AI-сервис с историей в SQLite, системным промптом и Function Calling.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    RateLimitError,
)

from config import settings
from services import db_service as db
from services.sheets_service import save_booking

if TYPE_CHECKING:
    from aiogram import Bot

logger = logging.getLogger(__name__)


class AIServiceError(Exception):
    pass


class AIServiceNetworkError(AIServiceError):
    pass


class AIServiceRateLimitError(AIServiceError):
    pass


class AIServiceAuthError(AIServiceError):
    pass


MAX_HISTORY_MESSAGES = 10
MAX_MESSAGE_CHARS = 4000
MAX_TOOL_ITERATIONS = 3

_KNOWLEDGE_PATH = Path(__file__).resolve().parent.parent / "knowledge.txt"

_client: AsyncOpenAI | None = None
_user_locks: dict[int, asyncio.Lock] = {}
_knowledge_cache: str | None = None


CREATE_BOOKING_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "create_booking",
        "description": (
            "Создаёт запись клиента на услугу. Вызывай ТОЛЬКО когда у тебя есть "
            "имя, номер телефона и услуга. После успешного вызова вежливо подтверди запись."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Имя клиента"},
                "phone": {"type": "string", "description": "Номер телефона клиента"},
                "service": {"type": "string", "description": "Услуга"},
                "comment": {"type": "string", "description": "Комментарий (необязательно)"},
            },
            "required": ["name", "phone", "service"],
            "additionalProperties": False,
        },
    },
}


def _get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
        )
        logger.info(
            "AsyncOpenAI клиент создан: base_url=%s, model=%s",
            settings.openai_base_url,
            settings.openai_model,
        )
    return _client


def _load_knowledge() -> str:
    global _knowledge_cache
    if _knowledge_cache is not None:
        return _knowledge_cache

    if not _KNOWLEDGE_PATH.exists():
        logger.warning("knowledge.txt не найден: %s", _KNOWLEDGE_PATH)
        _knowledge_cache = ""
        return _knowledge_cache

    try:
        _knowledge_cache = _KNOWLEDGE_PATH.read_text(encoding="utf-8").strip()
        logger.info("knowledge.txt загружен (%d символов)", len(_knowledge_cache))
    except Exception:
        logger.exception("Не удалось прочитать knowledge.txt")
        _knowledge_cache = ""
    return _knowledge_cache


def _build_system_prompt(knowledge: str) -> str:
    return (
        "Ты — вежливый администратор компании. Твои правила:\n"
        "1. Отвечай только на основе прайса/базы знаний ниже. Если информации нет — "
        "скажи, что уточнишь у менеджера, и не выдумывай цены или услуги.\n"
        "2. Уточняй проблему клиента наводящими вопросами, если она не ясна.\n"
        "3. Пиши коротко, по делу, вежливо, без канцелярита.\n"
        "4. Когда клиент сообщил имя, номер телефона и услугу — вызови инструмент "
        "create_booking. НЕ выдумывай данные — вызывай только если клиент их написал.\n"
        "5. Поведение после вызова create_booking (поле 'status'):\n"
        "   - status='ok'       → подтверди запись, повтори услугу и имя, поблагодари.\n"
        "   - status='partial'  → извинись: данные переданы администратору, но автосохранение "
        "не удалось.\n"
        "   - status='error'    → извинись за технический сбой, НЕ подтверждай запись.\n"
        "\n"
        "=== БАЗА ЗНАНИЙ / ПРАЙС ===\n"
        f"{knowledge or 'Информация временно недоступна.'}\n"
        "=== КОНЕЦ БАЗЫ ЗНАНИЙ ==="
    )


def _get_lock(user_id: int) -> asyncio.Lock:
    lock = _user_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _user_locks[user_id] = lock
    return lock


def _sanitize(text: str) -> str:
    return text[:MAX_MESSAGE_CHARS]


async def _call_completions(client: AsyncOpenAI, messages: list[dict[str, Any]]):
    try:
        return await client.chat.completions.create(
            model=settings.openai_model,
            messages=messages,
            tools=[CREATE_BOOKING_TOOL],
            tool_choice="auto",
            temperature=0.5,
            max_tokens=600,
        )
    except (APIConnectionError, APITimeoutError) as exc:
        raise AIServiceNetworkError("AI API connection failed") from exc
    except RateLimitError as exc:
        raise AIServiceRateLimitError("AI API rate limit exceeded") from exc
    except AuthenticationError as exc:
        raise AIServiceAuthError("AI API authentication failed") from exc
    except APIError as exc:
        raise AIServiceError(f"AI API error: {exc}") from exc
    except Exception as exc:
        raise AIServiceError(f"Unexpected AI error: {exc}") from exc


async def _notify_admin(
    bot: "Bot | None",
    *,
    booking_id: int | None,
    user_id: int,
    username: str | None,
    name: str,
    phone: str,
    service: str,
    comment: str,
    sheets_saved: bool,
) -> bool:
    if bot is None or not settings.admin_chat_id:
        return False

    status_line = "✅ Сохранено в Sheets" if sheets_saved else "⚠️ Не сохранено в Sheets"
    text = (
        f"📅 <b>Новая запись #{booking_id or '—'}</b>\n"
        f"👤 Имя: {html.escape(name)}\n"
        f"📞 Телефон: {html.escape(phone)}\n"
        f"🛠 Услуга: {html.escape(service)}\n"
        f"💬 Комментарий: {html.escape(comment) if comment else '—'}\n"
        f"🆔 Клиент: {html.escape(username or str(user_id))}\n"
        f"📊 Статус: {status_line}"
    )

    reply_markup = None
    if not sheets_saved and booking_id:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
        reply_markup = InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(
                    text="🔁 Повторить запись в Sheets",
                    callback_data=f"admin:retry_sheet:{booking_id}",
                )
            ]]
        )

    try:
        await bot.send_message(
            chat_id=settings.admin_chat_id,
            text=text,
            reply_markup=reply_markup,
        )
        return True
    except Exception:
        logger.exception("Не удалось уведомить админа (chat_id=%s)", settings.admin_chat_id)
        return False


async def _run_create_booking(
    args: dict[str, Any],
    *,
    user_id: int,
    username: str | None,
    bot: "Bot | None",
) -> str:
    name = str(args.get("name", "")).strip()
    phone = str(args.get("phone", "")).strip()
    service = str(args.get("service", "")).strip()
    comment = str(args.get("comment", "")).strip()

    if not (name and phone and service):
        return json.dumps(
            {"status": "error", "message": "Не хватает обязательных полей: name, phone, service"},
            ensure_ascii=False,
        )

    # 1) Всегда сохраняем в локальную БД — чтобы админ видел запись даже при сбое Sheets
    booking_id: int | None = None
    try:
        booking_id = await db.save_booking(
            user_id=user_id,
            username=username,
            name=name,
            phone=phone,
            service=service,
            comment=comment,
        )
    except Exception:
        logger.exception("Не удалось сохранить запись в локальную БД")

    # 2) Пытаемся записать в Google Sheets
    saved = False
    try:
        await save_booking(
            user_id=user_id,
            username=username,
            name=name,
            phone=phone,
            service=service,
            comment=comment,
        )
        saved = True
    except Exception:
        logger.exception("Ошибка записи в Google Sheets для user_id=%s", user_id)

    # 3) Уведомляем админа в Telegram
    notified = await _notify_admin(
        bot,
        booking_id=booking_id,
        user_id=user_id,
        username=username,
        name=name,
        phone=phone,
        service=service,
        comment=comment,
        sheets_saved=saved,
    )

    # 4) Обновляем флаги в БД
    if booking_id is not None:
        try:
            await db.update_booking_flags(
                booking_id,
                sheets_saved=saved,
                admin_notified=notified,
            )
        except Exception:
            logger.exception("Не удалось обновить флаги записи #%s", booking_id)

    if saved:
        status = "ok"
    elif notified:
        status = "partial"
    else:
        status = "error"

    return json.dumps(
        {
            "status": status,
            "saved_to_sheets": saved,
            "admin_notified": notified,
            "name": name,
            "phone": phone,
            "service": service,
        },
        ensure_ascii=False,
    )


async def _execute_tool(
    tool_name: str,
    arguments_json: str,
    *,
    user_id: int,
    username: str | None,
    bot: "Bot | None",
) -> str:
    if tool_name == "create_booking":
        try:
            args = json.loads(arguments_json) if arguments_json else {}
        except json.JSONDecodeError:
            logger.error("Невалидный JSON аргументов: %r", arguments_json)
            return json.dumps({"status": "error", "message": "invalid arguments json"})
        return await _run_create_booking(args, user_id=user_id, username=username, bot=bot)

    logger.warning("Вызван неизвестный инструмент: %s", tool_name)
    return json.dumps({"status": "error", "message": f"unknown tool: {tool_name}"})


async def get_ai_response(
    user_id: int,
    prompt: str,
    *,
    bot: "Bot | None" = None,
    username: str | None = None,
) -> str:
    prompt = _sanitize(prompt.strip())
    if not prompt:
        return "Пожалуйста, напишите ваш вопрос."

    client = _get_client()
    system_prompt = _build_system_prompt(_load_knowledge())

    async with _get_lock(user_id):
        await db.add_message(user_id, username, "user", prompt)
        history = await db.get_recent_messages(user_id, MAX_HISTORY_MESSAGES)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *history,
        ]

        try:
            final_content: str | None = None

            for _ in range(MAX_TOOL_ITERATIONS):
                completion = await _call_completions(client, messages)
                choice = completion.choices[0].message

                if not choice.tool_calls:
                    final_content = (choice.content or "").strip()
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": choice.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.function.name,
                                    "arguments": tc.function.arguments,
                                },
                            }
                            for tc in choice.tool_calls
                        ],
                    }
                )

                for tc in choice.tool_calls:
                    logger.info(
                        "Tool call user_id=%s: %s(%s)",
                        user_id, tc.function.name, tc.function.arguments,
                    )
                    result = await _execute_tool(
                        tc.function.name,
                        tc.function.arguments,
                        user_id=user_id,
                        username=username,
                        bot=bot,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": result,
                        }
                    )

            if final_content is None:
                final_content = "Извините, не удалось обработать запрос. Попробуйте ещё раз."
            if not final_content:
                final_content = "Извините, не удалось сформулировать ответ."

            await db.add_message(user_id, username, "assistant", final_content)
            return final_content

        except Exception:
            await db.delete_last_user_message(user_id)
            raise


async def reset_history(user_id: int) -> None:
    async with _get_lock(user_id):
        await db.clear_messages(user_id)
    logger.info("История пользователя %s сброшена", user_id)