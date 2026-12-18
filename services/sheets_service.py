"""
Запись записей клиентов в Google Sheets через gspread.

Синхронные вызовы gspread обёрнуты в asyncio.to_thread, чтобы не блокировать
event loop. Клиент и worksheet инициализируются лениво (singleton).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import gspread
from google.oauth2.service_account import Credentials

from config import settings

logger = logging.getLogger(__name__)

_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
_HEADER = [
    "Дата/время (UTC)",
    "user_id",
    "username",
    "Имя",
    "Телефон",
    "Услуга",
    "Комментарий",
]

_worksheet: gspread.Worksheet | None = None
_header_checked = False
_sheet_lock = asyncio.Lock()


def _get_worksheet_sync() -> gspread.Worksheet:
    global _worksheet
    if _worksheet is not None:
        return _worksheet

    if not settings.google_sheets_id:
        raise RuntimeError("GOOGLE_SHEETS_ID не задан")

    creds = Credentials.from_service_account_file(
        settings.google_credentials_path,
        scopes=_SCOPES,
    )
    client = gspread.authorize(creds)
    _worksheet = client.open_by_key(settings.google_sheets_id).sheet1
    logger.info("Google Sheets: подключение к %s", settings.google_sheets_id)
    return _worksheet


def _append_booking_sync(row: list[str]) -> None:
    global _header_checked
    ws = _get_worksheet_sync()
    if not _header_checked:
        try:
            existing = ws.get_all_values()
            if not existing:
                ws.append_row(_HEADER, value_input_option="USER_ENTERED")
                logger.info("Google Sheets: добавлен заголовок")
        except Exception:
            logger.exception("Не удалось проверить/создать заголовок таблицы")
        _header_checked = True
    ws.append_row(row, value_input_option="USER_ENTERED")


async def save_booking(
    *,
    user_id: int,
    username: str | None,
    name: str,
    phone: str,
    service: str,
    comment: str = "",
) -> None:
    """
    Добавляет строку-запись в Google Sheets.

    :raises: любое исключение gspread — вызывающий код (ai_service) его обработает.
    """
    row = [
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        str(user_id),
        username or "",
        name,
        phone,
        service,
        comment,
    ]
    async with _sheet_lock:
        await asyncio.to_thread(_append_booking_sync, row)
    logger.info(
        "Booking saved to sheets: user_id=%s name=%s phone=%s service=%s",
        user_id, name, phone, service,
    )