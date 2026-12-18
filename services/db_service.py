"""
Асинхронное хранилище на aiosqlite:
- messages   — история диалогов
- bookings   — записи клиентов
- kv         — настройки (например, ai_enabled)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from config import BASE_DIR, settings

_db: aiosqlite.Connection | None = None
_write_lock = asyncio.Lock()


def _resolve_db_path() -> Path:
    path = Path(settings.db_path)
    if not path.is_absolute():
        path = BASE_DIR / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def init_db() -> None:
    global _db
    if _db is not None:
        return

    db_path = _resolve_db_path()
    _db = await aiosqlite.connect(db_path)
    _db.row_factory = aiosqlite.Row
    await _db.execute("PRAGMA journal_mode=WAL;")
    await _db.execute("PRAGMA foreign_keys=ON;")

    await _db.executescript(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_messages_user_id
            ON messages(user_id, id DESC);

        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            service TEXT NOT NULL,
            comment TEXT DEFAULT '',
            sheets_saved INTEGER DEFAULT 0,
            admin_notified INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS kv (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )
    await _db.commit()


async def close_db() -> None:
    global _db
    if _db is not None:
        await _db.close()
        _db = None


def _get_db() -> aiosqlite.Connection:
    if _db is None:
        raise RuntimeError("БД не инициализирована. Вызовите await init_db()")
    return _db


# ---------------------------------------------------------------------------
# Сообщения
# ---------------------------------------------------------------------------

async def add_message(user_id: int, username: str | None, role: str, content: str) -> None:
    db = _get_db()
    async with _write_lock:
        await db.execute(
            "INSERT INTO messages(user_id, username, role, content, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, username, role, content, _now()),
        )
        await db.commit()


async def get_recent_messages(user_id: int, limit: int = 10) -> list[dict[str, str]]:
    db = _get_db()
    cursor = await db.execute(
        "SELECT role, content FROM messages WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    )
    rows = await cursor.fetchall()
    await cursor.close()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


async def delete_last_user_message(user_id: int) -> None:
    db = _get_db()
    async with _write_lock:
        await db.execute(
            "DELETE FROM messages WHERE id = ("
            "  SELECT id FROM messages WHERE user_id = ? AND role = 'user' "
            "  ORDER BY id DESC LIMIT 1"
            ")",
            (user_id,),
        )
        await db.commit()


async def clear_messages(user_id: int) -> None:
    db = _get_db()
    async with _write_lock:
        await db.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
        await db.commit()


async def get_recent_users(limit: int = 10) -> list[dict[str, Any]]:
    db = _get_db()
    cursor = await db.execute(
        """
        SELECT user_id,
               MAX(username) AS username,
               COUNT(*) AS msg_count,
               MAX(created_at) AS last_seen
        FROM messages
        GROUP BY user_id
        ORDER BY MAX(id) DESC
        LIMIT ?
        """,
        (limit,),
    )
    rows = await cursor.fetchall()
    await cursor.close()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Записи (bookings)
# ---------------------------------------------------------------------------

async def save_booking(
    *,
    user_id: int,
    username: str | None,
    name: str,
    phone: str,
    service: str,
    comment: str = "",
) -> int:
    db = _get_db()
    async with _write_lock:
        cursor = await db.execute(
            "INSERT INTO bookings(user_id, username, name, phone, service, comment, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, username, name, phone, service, comment, _now()),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def update_booking_flags(booking_id: int, *, sheets_saved: bool, admin_notified: bool) -> None:
    db = _get_db()
    async with _write_lock:
        await db.execute(
            "UPDATE bookings SET sheets_saved = ?, admin_notified = ? WHERE id = ?",
            (int(sheets_saved), int(admin_notified), booking_id),
        )
        await db.commit()


async def get_booking(booking_id: int) -> dict[str, Any] | None:
    db = _get_db()
    cursor = await db.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,))
    row = await cursor.fetchone()
    await cursor.close()
    return dict(row) if row else None


async def get_recent_bookings(limit: int = 10, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    db = _get_db()
    total_cur = await db.execute("SELECT COUNT(*) AS c FROM bookings")
    total_row = await total_cur.fetchone()
    await total_cur.close()
    total = int(total_row["c"]) if total_row else 0

    cursor = await db.execute(
        "SELECT * FROM bookings ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    rows = await cursor.fetchall()
    await cursor.close()
    return [dict(r) for r in rows], total


async def get_stats() -> dict[str, int]:
    db = _get_db()
    stats: dict[str, int] = {}
    queries = {
        "users": "SELECT COUNT(DISTINCT user_id) FROM messages",
        "messages": "SELECT COUNT(*) FROM messages",
        "bookings": "SELECT COUNT(*) FROM bookings",
        "sheets_ok": "SELECT COUNT(*) FROM bookings WHERE sheets_saved = 1",
    }
    for key, sql in queries.items():
        cur = await db.execute(sql)
        row = await cur.fetchone()
        stats[key] = int(row[0]) if row else 0
        await cur.close()
    return stats


# ---------------------------------------------------------------------------
# Настройки (kv)
# ---------------------------------------------------------------------------

async def get_ai_enabled() -> bool:
    db = _get_db()
    cur = await db.execute("SELECT value FROM kv WHERE key = 'ai_enabled'")
    row = await cur.fetchone()
    await cur.close()
    if row is None:
        return True
    return row["value"] == "1"


async def set_ai_enabled(enabled: bool) -> None:
    db = _get_db()
    async with _write_lock:
        await db.execute(
            "INSERT INTO kv(key, value) VALUES ('ai_enabled', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ("1" if enabled else "0",),
        )
        await db.commit()