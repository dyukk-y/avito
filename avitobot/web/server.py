"""Веб-сервер приложения: страница, API и /health. Живёт в одном процессе с ботом."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

from aiogram import Bot
from aiogram.types import MenuButtonDefault, MenuButtonWebApp, WebAppInfo
from aiohttp import ClientError, ClientSession, ClientTimeout, web

from ..db import repo
from ..monitor.service import Monitor
from ..runtime import Runtime
from .api import CTX, USER, Ctx, Fail, routes
from .auth import Denied, who
from .forms import Bad

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
TYPES = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".svg": "image/svg+xml", ".txt": "text/plain"}
HEADERS = {
    # Только свои скрипты и стили; картинки — с сайтов объявлений; открыть в рамке может лишь Telegram Web
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; "
                               "img-src 'self' https: data:; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors https://web.telegram.org https://*.telegram.org",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def _load() -> tuple[str, dict[str, tuple[bytes, str]], bytes]:
    """Файлы страницы в памяти; версия в адресе — чтобы после обновления бота Telegram не показывал старое."""
    files = {p.relative_to(STATIC).as_posix(): (p.read_bytes(), TYPES[p.suffix])
             for p in sorted(STATIC.rglob("*")) if p.suffix in TYPES}
    index = (STATIC / "index.html").read_bytes()
    h = hashlib.sha256(index)
    for name, (data, _) in files.items():
        h.update(name.encode() + data)
    version = h.hexdigest()[:12]
    return version, files, index.replace(b"%V%", version.encode())


@web.middleware
async def guard(request: web.Request, handler):
    """Вход, понятные ошибки и заголовки безопасности — для всех ответов."""
    try:
        if request.path.startswith("/api/"):
            request[USER] = await who(request.headers.get("Authorization", ""), request.app[CTX].rt)
        response = await handler(request)
    except Denied as exc:
        response = _error(401 if exc.code == "login" else 403, exc.text, exc.code)
    except Bad as exc:
        response = _error(400, str(exc))
    except Fail as exc:
        response = _error(exc.status, exc.text, exc.code)
    except web.HTTPException as exc:
        response = _error(exc.status, "Такой страницы нет" if exc.status == 404 else "Запрос не принят")
    except Exception:
        log.exception("Ошибка приложения: %s %s", request.method, request.path)
        response = _error(500, "Что-то пошло не так. Попробуйте ещё раз")
    response.headers.update(HEADERS)
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def _error(status: int, text: str, code: str = "") -> web.Response:
    return web.json_response({"error": text, "code": code}, status=status)


def build_app(monitor: Monitor, rt: Runtime) -> web.Application:
    version, files, index = _load()
    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app[CTX] = Ctx(monitor, rt)

    async def page(_: web.Request) -> web.Response:
        return web.Response(body=index, content_type="text/html", charset="utf-8", headers={"Cache-Control": "no-cache"})

    async def asset(request: web.Request) -> web.Response:
        found = files.get(request.match_info["path"])
        if found is None:
            raise web.HTTPNotFound
        fresh = request.match_info["v"] == version
        return web.Response(body=found[0], content_type=found[1], charset="utf-8" if found[1].startswith("text/") else None,
                            headers={"Cache-Control": "public, max-age=31536000, immutable" if fresh else "no-cache"})

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True, "app": "avitobot", "monitor": monitor.alive})

    app.router.add_get("/", page)
    app.router.add_get("/health", health)
    app.router.add_get("/s/{v}/{path:.+}", asset)
    app.router.add_routes(routes)
    return app


async def start_web(monitor: Monitor, rt: Runtime) -> web.AppRunner | None:
    """Поднимает сервер, если хостинг дал порт или адрес. Не вышло — бот всё равно работает, просто без приложения."""
    port = rt.settings.port
    if not port:
        return None
    runner = web.AppRunner(build_app(monitor, rt), access_log=None)
    try:
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except OSError as exc:
        log.warning("Приложение не запустилось: порт %d занят или недоступен (%s). Бот работает в чате", port, exc)
        await runner.cleanup()
        return None
    log.info("Приложение: порт %d, адрес %s", port, rt.settings.app_url or "не задан — нужен домен, см. /app")
    return runner


async def probe(url: str, port: int) -> str:
    """Открывается ли приложение снаружи — и если нет, что поправить на хостинге."""
    try:
        async with ClientSession(timeout=ClientTimeout(total=12)) as s, s.get(f"{url}health", allow_redirects=False) as r:
            data = await r.json(content_type=None) if r.status == 200 else None
            if isinstance(data, dict) and data.get("app") == "avitobot":
                return "✅ Приложение открывается. Кнопка — слева от поля ввода и в «🏠 Главное»."
            status = r.status
    except (ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
        log.info("Проверка адреса приложения: %s", exc)
        return (f"⏳ Адрес {url} не отвечает.\nНовый домен включается не сразу — подождите 5 минут и проверьте ещё раз. "
                "Если не помогло, перезапустите бота в панели хостинга.")
    return (f"⚠️ Адрес {url} работает, но до бота запрос не доходит (ответ {status}).\nПроверьте, что в панели хостинга для домена "
            f"указан порт <b>{port}</b>, сохраните и перезапустите бота.")


async def set_menu_button(bot: Bot, url: str) -> None:
    """Кнопка «Приложение» слева от поля ввода. Без адреса убираем её — но только если сами и ставили."""
    try:
        if url:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Приложение", web_app=WebAppInfo(url=url)))
            await repo.kv_set("menu_button", "app")
        elif (await repo.kv_all()).get("menu_button") == "app":
            await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
            await repo.kv_set("menu_button", "")
    except Exception as exc:
        log.warning("Не удалось обновить кнопку меню: %s", exc)
