"""
AI-сервис с историей диалога, системным промптом и Function Calling.

Инструменты:
    create_booking(name, phone, service, comment) — запись клиента:
        1) пишет строку в Google Sheets;
        2) уведомляет админа в Telegram;
        3) возвращает модели JSON-результат.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    RateLimitError,
)

from config import settings
from services.sheets_service import save_booking

if TYPE_CHECKING:
    from aiogram import Bot

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Кастомные исключения
# ---------------------------------------------------------------------------

class AIServiceError(Exception):
    """Базовая ошибка AI-сервиса."""


class AIServiceNetworkError(AIServiceError):
    """Не удалось связаться с AI API (сеть/таймаут)."""


class AIServiceRateLimitError(AIServiceError):
    """Превышен лимит запросов к AI API."""


class AIServiceAuthError(AIServiceError):
    """Ошибка аутентификации в AI API (неверный ключ)."""


# ---------------------------------------------------------------------------
# Константы и типы
# ---------------------------------------------------------------------------

MAX_HISTORY_MESSAGES = 10
MAX_MESSAGE_CHARS = 4000
MAX_TOOL_ITERATIONS = 3

_KNOWLEDGE_PATH = Path(__file__).resolve().parent.parent / "knowledge.txt"


class ChatMessage(TypedDict):
    role: str
    content: str


# ---------------------------------------------------------------------------
# Состояние (in-memory)
# ---------------------------------------------------------------------------

_client: AsyncOpenAI | None = None
_history: dict[int, list[dict[str, Any]]] = {}
_user_locks: dict[int, asyncio.Lock] = {}
_knowledge_cache: str | None = None


# ---------------------------------------------------------------------------
# Схема инструмента
# ---------------------------------------------------------------------------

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
                "service": {"type": "string", "description": "Услуга, на которую записывают"},
                "comment": {
                    "type": "string",
                    "description": "Дополнительный комментарий (необязательно)",
                },
            },
            "required": ["name", "phone", "service"],
            "additionalProperties": False,
        },
    },
}


# ---------------------------------------------------------------------------
# Клиент, база знаний, системный промпт
# ---------------------------------------------------------------------------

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
        "create_booking. НЕ выдумывай данные — вызывай только если клиент их "
        "действительно написал.\n"
        "5. Поведение после вызова create_booking (поле 'status' в результате):\n"
        "   - status='ok'       → подтверди запись, повтори услугу и имя, поблагодари.\n"
        "   - status='partial'  → извинись, скажи что данные переданы администратору, "
        "но сохранить автоматически не удалось — с клиентом свяжутся.\n"
        "   - status='error'    → извинись, скажи что запись не удалась из-за "
        "технического сбоя, предложи попробовать позже или связаться с менеджером "
        "напрямую. НЕ подтверждай запись как состоявшуюся.\n"
        "\n"
        "=== БАЗА ЗНАНИЙ / ПРАЙС ===\n"
        f"{knowledge or 'Информация временно недоступна.'}\n"
        "=== КОНЕЦ БАЗЫ ЗНАНИЙ ==="
    )


# ---------------------------------------------------------------------------
# История и блокировки
# ---------------------------------------------------------------------------

def _get_lock(user_id: int) -> asyncio.Lock:
    lock = _user_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _user_locks[user_id] = lock
    return lock


def _trim(history: list[dict[str, Any]]) -> None:
    if len(history) > MAX_HISTORY_MESSAGES:
        del history[: len(history) - MAX_HISTORY_MESSAGES]


def _sanitize(text: str) -> str:
    return text[:MAX_MESSAGE_CHARS]


# ---------------------------------------------------------------------------
# Вызов API (единая точка обёртки над исключениями openai)
# ---------------------------------------------------------------------------

async def _call_completions(client: AsyncOpenAI, messages: list[dict[str, Any]]):
    """Обёртка над `chat.completions.create` с переводом исключений openai в наши."""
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


# ---------------------------------------------------------------------------
# Выполнение инструментов
# ---------------------------------------------------------------------------

async def _notify_admin(
    bot: "Bot | None",
    *,
    user_id: int,
    username: str | None,
    name: str,
    phone: str,
    service: str,
    comment: str,
) -> bool:
    if bot is None or not settings.admin_chat_id:
        return False

    text = (
        "📅 <b>Новая запись</b>\n"
        f"👤 Имя: {html.escape(name)}\n"
        f"📞 Телефон: {html.escape(phone)}\n"
        f"🛠 Услуга: {html.escape(service)}\n"
        f"💬 Комментарий: {html.escape(comment) if comment else '—'}\n"
        f"🆔 Клиент: {html.escape(username or str(user_id))}"
    )
    try:
        await bot.send_message(chat_id=settings.admin_chat_id, text=text)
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

    notified = await _notify_admin(
        bot,
        user_id=user_id,
        username=username,
        name=name,
        phone=phone,
        service=service,
        comment=comment,
    )

    # Итоговый статус для модели:
    #   ok      — запись сохранена в таблицу;
    #   partial — в таблицу не сохранили, но админ уведомлён;
    #   error   — не сохранили и не уведомили (совсем плохо).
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


# ---------------------------------------------------------------------------
# Публичный API
# ---------------------------------------------------------------------------

async def get_ai_response(
    user_id: int,
    prompt: str,
    *,
    bot: "Bot | None" = None,
    username: str | None = None,
) -> str:
    """
    Ответ AI с учётом истории и Function Calling.

    :raises AIServiceNetworkError | AIServiceRateLimitError |
            AIServiceAuthError   | AIServiceError
    """
    prompt = _sanitize(prompt.strip())
    if not prompt:
        return "Пожалуйста, напишите ваш вопрос."

    client = _get_client()
    system_prompt = _build_system_prompt(_load_knowledge())

    async with _get_lock(user_id):
        history = _history.setdefault(user_id, [])
        history.append({"role": "user", "content": prompt})
        _trim(history)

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

                # Сообщение ассистента с tool_calls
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

                # Выполняем инструменты и возвращаем результаты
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

            history.append({"role": "assistant", "content": final_content})
            _trim(history)

            return final_content

        except Exception:
            # Откат последнего сообщения пользователя — история остаётся консистентной.
            if history and history[-1]["role"] == "user":
                history.pop()
            raise


async def reset_history(user_id: int) -> None:
    async with _get_lock(user_id):
        _history.pop(user_id, None)
    logger.info("История пользователя %s сброшена", user_id)


def get_history_length(user_id: int) -> int:
    return len(_history.get(user_id, []))