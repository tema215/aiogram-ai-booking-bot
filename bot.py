import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from config import settings
from handlers.admin import router as admin_router
from handlers.user import router as user_router
from services import db_service


async def main() -> None:
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    logger = logging.getLogger(__name__)

    await db_service.init_db()
    logger.info("SQLite инициализирована")

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())

    # Важно: админский роутер подключаем раньше пользовательского,
    # чтобы /admin и callback-и не перехватывались F.text.
    dp.include_router(admin_router)
    dp.include_router(user_router)

    logger.info("Запуск бота...")
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await db_service.close_db()
        logger.info("Бот остановлен.")


if __name__ == "__main__":
    asyncio.run(main())