"""Сборка и запуск бота."""
from __future__ import annotations

import asyncio
import logging
import signal

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent

from .avito.fetcher import Fetcher
from .bot.handlers import build_router
from .bot.middlewares import AccessMiddleware
from .config import Settings, settings
from .db.session import close_db, init_db
from .monitor.service import Monitor

log = logging.getLogger("avitobot")

COMMANDS = [
    BotCommand(command="start", description="Меню и помощь"),
    BotCommand(command="searches", description="Мои поиски"),
    BotCommand(command="new", description="Новый поиск"),
    BotCommand(command="favorites", description="Избранное"),
    BotCommand(command="settings", description="Настройки"),
    BotCommand(command="status", description="Статус мониторинга"),
    BotCommand(command="cancel", description="Отменить ввод"),
]


def build_dispatcher(cfg: Settings, monitor: Monitor) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    access = AccessMiddleware(cfg)
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    dp.include_router(build_router())
    dp["settings"] = cfg
    dp["monitor"] = monitor

    @dp.errors()
    async def on_error(event: ErrorEvent) -> bool:
        log.exception("Ошибка обработки апдейта: %s", event.exception, exc_info=event.exception)
        upd = event.update
        try:
            if upd.callback_query:
                await upd.callback_query.answer("Что-то пошло не так, попробуйте ещё раз", show_alert=True)
            elif upd.message:
                await upd.message.answer("😔 Что-то пошло не так. Попробуйте ещё раз или нажмите /start")
        except Exception:
            pass
        return True

    return dp


async def run(cfg: Settings = settings) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    if not cfg.BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN (переменная окружения или файл .env)")

    await init_db(cfg.database_url)
    session = AiohttpSession(proxy=cfg.BOT_PROXY) if cfg.BOT_PROXY else None
    bot = Bot(cfg.BOT_TOKEN, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    fetcher = Fetcher(cfg.proxies, cfg.FETCH_MODE, cfg.REQUEST_GAP, cfg.CHROMIUM_PATH or None, cfg.BROWSER_HEADLESS)
    monitor = Monitor(bot, fetcher, cfg)
    dp = build_dispatcher(cfg, monitor)

    me = await bot.get_me()
    log.info("Бот @%s: режим %s, прокси %d, загрузка %s, база %s", me.username,
             "закрытый" if cfg.is_private else "открытый", len(cfg.proxies), fetcher.mode, cfg.database_url)
    try:
        await bot.set_my_commands(COMMANDS)
    except Exception:
        log.warning("Не удалось установить меню команд")

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, lambda: asyncio.ensure_future(dp.stop_polling()))
        except (NotImplementedError, RuntimeError):
            pass

    monitor.start()
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, handle_signals=False)
    finally:
        await monitor.stop()
        await fetcher.close()
        await bot.session.close()
        await close_db()
        log.info("Бот остановлен")
