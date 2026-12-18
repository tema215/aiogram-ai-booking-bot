"""
Админ-панель внутри Telegram (inline-кнопки).
Доступна только settings.admin_chat_id.
"""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter, Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import settings
from services import db_service as db
from services.sheets_service import save_booking

logger = logging.getLogger(__name__)

router = Router(name="admin_router")


class IsAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return (
            event.from_user is not None
            and settings.admin_chat_id != 0
            and event.from_user.id == settings.admin_chat_id
        )


router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

PAGE_SIZE = 5


async def _safe_edit(
    message: Message | None,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    if message is None:
        return
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc):
            raise


def _menu_kb(ai_enabled: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📋 Записи", callback_data="admin:bookings:0"),
                InlineKeyboardButton(text="📊 Статистика", callback_data="admin:stats"),
            ],
            [
                InlineKeyboardButton(text="👥 Пользователи", callback_data="admin:users"),
                InlineKeyboardButton(
                    text=f"🤖 ИИ: {'ВКЛ ✅' if ai_enabled else 'ВЫКЛ ⛔'}",
                    callback_data="admin:ai_toggle",
                ),
            ],
        ]
    )


async def _render_menu() -> tuple[str, InlineKeyboardMarkup]:
    ai_enabled = await db.get_ai_enabled()
    text = "🛠 <b>Админ-панель</b>\n\nВыберите раздел:"
    return text, _menu_kb(ai_enabled)


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    text, kb = await _render_menu()
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "admin:menu")
async def cb_menu(callback: CallbackQuery) -> None:
    text, kb = await _render_menu()
    await _safe_edit(callback.message, text, kb)
    await callback.answer()


@router.callback_query(F.data == "admin:ai_toggle")
async def cb_ai_toggle(callback: CallbackQuery) -> None:
    current = await db.get_ai_enabled()
    await db.set_ai_enabled(not current)
    text, kb = await _render_menu()
    await _safe_edit(callback.message, text, kb)
    await callback.answer("ИИ включён" if not current else "ИИ выключен")


@router.callback_query(F.data == "admin:stats")
async def cb_stats(callback: CallbackQuery) -> None:
    stats = await db.get_stats()
    text = (
        "📊 <b>Статистика</b>\n\n"
        f"👥 Уникальных пользователей: <b>{stats['users']}</b>\n"
        f"💬 Сообщений в БД: <b>{stats['messages']}</b>\n"
        f"📅 Всего записей: <b>{stats['bookings']}</b>\n"
        f"✅ Записано в Sheets: <b>{stats['sheets_ok']}</b>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:menu")]]
    )
    await _safe_edit(callback.message, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:bookings:"))
async def cb_bookings(callback: CallbackQuery) -> None:
    offset = int(callback.data.split(":")[2]) if callback.data else 0
    bookings, total = await db.get_recent_bookings(limit=PAGE_SIZE, offset=offset)

    if not bookings:
        text = "📋 Записей пока нет."
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:menu")]]
        )
        await _safe_edit(callback.message, text, kb)
        await callback.answer()
        return

    lines = [f"📋 <b>Записи</b> (всего: {total})\n"]
    for b in bookings:
        flag = "✅" if b["sheets_saved"] else "⚠️"
        lines.append(
            f"{flag} <b>#{b['id']}</b> {html.escape(b['name'])} | "
            f"{html.escape(b['phone'])}\n"
            f"    🛠 {html.escape(b['service'])} | {b['created_at']}\n"
        )

    rows: list[list[InlineKeyboardButton]] = []
    for b in bookings:
        if not b["sheets_saved"]:
            rows.append([
                InlineKeyboardButton(
                    text=f"🔁 Повторить #{b['id']} в Sheets",
                    callback_data=f"admin:retry_sheet:{b['id']}",
                )
            ])

    nav: list[InlineKeyboardButton] = []
    if offset > 0:
        nav.append(
            InlineKeyboardButton(
                text="◀️ Назад",
                callback_data=f"admin:bookings:{max(0, offset - PAGE_SIZE)}",
            )
        )
    if offset + PAGE_SIZE < total:
        nav.append(
            InlineKeyboardButton(
                text="Вперёд ▶️",
                callback_data=f"admin:bookings:{offset + PAGE_SIZE}",
            )
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🏠 Меню", callback_data="admin:menu")])

    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    await _safe_edit(callback.message, "\n".join(lines), kb)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:retry_sheet:"))
async def cb_retry_sheet(callback: CallbackQuery) -> None:
    booking_id = int(callback.data.split(":")[2]) if callback.data else 0
    booking = await db.get_booking(booking_id)
    if not booking:
        await callback.answer("Запись не найдена", show_alert=True)
        return

    try:
        await save_booking(
            user_id=booking["user_id"],
            username=booking["username"],
            name=booking["name"],
            phone=booking["phone"],
            service=booking["service"],
            comment=booking["comment"] or "",
        )
    except Exception as exc:
        logger.exception("Не удалось повторить запись #%s в Sheets", booking_id)
        await callback.answer(f"Ошибка Sheets: {exc}", show_alert=True)
        return

    await db.update_booking_flags(
        booking_id,
        sheets_saved=True,
        admin_notified=bool(booking["admin_notified"]),
    )
    await callback.answer(f"Запись #{booking_id} сохранена в Sheets ✅", show_alert=True)

    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass


async def _render_users(callback: CallbackQuery) -> None:
    users = await db.get_recent_users(limit=10)
    if not users:
        text = "👥 Пользователей пока нет."
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:menu")]]
        )
        await _safe_edit(callback.message, text, kb)
        return

    lines = ["👥 <b>Последние пользователи</b>\n"]
    rows: list[list[InlineKeyboardButton]] = []
    for u in users:
        username = u["username"] or "—"
        lines.append(
            f"• <code>{u['user_id']}</code> (@{html.escape(username)}) — "
            f"{u['msg_count']} сообщ., {u['last_seen']}"
        )
        rows.append([
            InlineKeyboardButton(
                text=f"📜 Диалог {u['user_id']}",
                callback_data=f"admin:user_dialog:{u['user_id']}",
            ),
            InlineKeyboardButton(
                text="🗑 Сброс",
                callback_data=f"admin:reset_user:{u['user_id']}",
            ),
        ])

    rows.append([InlineKeyboardButton(text="🏠 Меню", callback_data="admin:menu")])
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    await _safe_edit(callback.message, "\n".join(lines), kb)


@router.callback_query(F.data == "admin:users")
async def cb_users(callback: CallbackQuery) -> None:
    await _render_users(callback)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:user_dialog:"))
async def cb_user_dialog(callback: CallbackQuery) -> None:
    user_id = int(callback.data.split(":")[2]) if callback.data else 0
    messages = await db.get_recent_messages(user_id, limit=10)

    if not messages:
        text = f"📜 У пользователя <code>{user_id}</code> нет сообщений."
    else:
        lines = [f"📜 <b>Последние сообщения</b> <code>{user_id}</code>\n"]
        for m in messages:
            who = "👤" if m["role"] == "user" else "🤖"
            lines.append(f"{who} {html.escape(m['content'][:300])}")
        text = "\n".join(lines)

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ К пользователям", callback_data="admin:users")],
            [InlineKeyboardButton(text="🏠 Меню", callback_data="admin:menu")],
        ]
    )
    await _safe_edit(callback.message, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:reset_user:"))
async def cb_reset_user(callback: CallbackQuery) -> None:
    user_id = int(callback.data.split(":")[2]) if callback.data else 0
    await db.clear_messages(user_id)
    await _render_users(callback)
    await callback.answer(f"История пользователя {user_id} очищена", show_alert=True)