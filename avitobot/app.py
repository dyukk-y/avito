"""Сборка и запуск бота."""
from __future__ import annotations

import asyncio
import gc
import logging
import signal

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent, InlineKeyboardMarkup

from .avito.fetcher import Fetcher
from .bot.handlers import admin, build_router
from .bot.middlewares import AccessMiddleware
from .config import Settings, settings
from .db.session import close_db, init_db
from .doctor import trouble_text
from .monitor.service import Monitor, Note
from .runtime import Runtime
from .vault import Vault
from .web.server import set_menu_button, start_web

log = logging.getLogger("avitobot")

COMMANDS = [
    BotCommand(command="home", description="Главное: что нового и лучшее"),
    BotCommand(command="searches", description="Мои отслеживания"),
    BotCommand(command="new", description="Новое отслеживание"),
    BotCommand(command="price", description="Сколько стоит товар"),
    BotCommand(command="favorites", description="Избранное и сделки"),
    BotCommand(command="check", description="Проверить сообщение продавца на обман"),
    BotCommand(command="digest", description="Сводка за сутки и лучшее"),
    BotCommand(command="app", description="Приложение: лента и графики"),
    BotCommand(command="settings", description="Настройки"),
    BotCommand(command="status", description="Статус мониторинга"),
    BotCommand(command="help", description="Помощь"),
    BotCommand(command="cancel", description="Отменить ввод"),
]


def build_dispatcher(cfg: Settings, monitor: Monitor, rt: Runtime | None = None, vault: Vault | None = None) -> Dispatcher:
    rt = rt or Runtime(cfg)
    dp = Dispatcher(storage=MemoryStorage())
    access = AccessMiddleware(rt)
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    dp.include_router(build_router())
    dp["settings"] = cfg
    dp["monitor"] = monitor
    dp["rt"] = rt
    dp["vault"] = vault or Vault(monitor.bot, rt, monitor)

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


def _find_chromium() -> str | None:
    """Ищет установленный Chromium, чтобы браузерный режим работал без настройки."""
    import shutil
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        path = shutil.which(name)
        if path:
            return path
    return None


async def _connect(bot: Bot):
    """Проверка токена и связи с Telegram. Сеть может «моргнуть» — пробуем снова, неверный токен — сразу ясно."""
    from aiogram.exceptions import TelegramNetworkError, TelegramServerError, TelegramUnauthorizedError
    delay = 5
    while True:
        try:
            return await bot.get_me()
        except TelegramUnauthorizedError:
            raise SystemExit("Telegram не принял BOT_TOKEN: проверьте токен у @BotFather") from None
        except (TelegramNetworkError, TelegramServerError, OSError, asyncio.TimeoutError) as exc:
            log.warning("Нет связи с Telegram (%s) — повтор через %d с. Если так и будет: BOT_PROXY или BOT_API_URL",
                        exc, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)


async def tell_owner(monitor: Monitor, rt: Runtime, site: str, what: str) -> None:
    """Сайт, похоже, поменял страницу: говорит об этом владельцу и сразу даёт кнопку самопроверки."""
    if rt.home_chat:
        kb = InlineKeyboardMarkup(inline_keyboard=[[admin.button("🩺 Самопроверка", "doctor")]])
        await monitor.tell(f"trouble:{site}", Note(rt.home_chat, trouble_text(site, what), kb))


async def run(cfg: Settings = settings) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    if not cfg.BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN (переменная окружения или файл .env)")

    await init_db(cfg.database_url)
    rt = Runtime(cfg)
    await rt.load()
    session = None
    if cfg.BOT_PROXY or cfg.BOT_API_URL:
        from aiogram.client.telegram import TelegramAPIServer
        api = TelegramAPIServer.from_base(cfg.BOT_API_URL.rstrip("/")) if cfg.BOT_API_URL else None
        session = AiohttpSession(proxy=cfg.BOT_PROXY or None, **({"api": api} if api else {}))
    bot = Bot(cfg.BOT_TOKEN, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    fetcher = Fetcher(rt.proxies, rt.fetch_mode, cfg.REQUEST_GAP, cfg.CHROMIUM_PATH or _find_chromium(),
                      cfg.BROWSER_HEADLESS)
    rt.on_proxies_changed = fetcher.set_proxies
    rt.on_mode_changed = fetcher.set_mode
    monitor = Monitor(bot, fetcher, cfg)
    monitor.on_trouble = lambda site, what: tell_owner(monitor, rt, site, what)
    vault = Vault(bot, rt, monitor)
    rt.on_owner = vault.owner_claimed
    dp = build_dispatcher(cfg, monitor, rt, vault)

    try:
        me = await _connect(bot)
        await vault.wake()
    except BaseException:
        await fetcher.close()
        await bot.session.close()
        await close_db()
        raise
    owner = f"владелец {rt.owner_id}" if rt.owner_id else "владелец появится, когда кто-то первым напишет /start"
    log.info("Бот @%s запущен: %s, доступ закрытый, прокси %d, загрузка %s, база %s", me.username, owner,
             len(rt.proxies), fetcher.mode, cfg.database_url)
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
    vault.start()
    web_runner = await start_web(monitor, rt)
    await set_menu_button(bot, cfg.app_url if web_runner else "")
    gc.collect()
    gc.freeze()                    # всё загруженное при старте живёт до конца: сборщику незачем каждый раз это обходить (а это до 0,3 с)
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, handle_signals=False)
    finally:
        if web_runner:
            await web_runner.cleanup()
        await monitor.stop()
        await vault.stop()
        await fetcher.close()
        await bot.session.close()
        await close_db()
        log.info("Бот остановлен")
