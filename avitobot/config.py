"""Настройки бота из переменных окружения (или файла .env)."""
from __future__ import annotations

import re
from functools import cached_property
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


def _split_ids(raw: str) -> set[int]:
    out: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    BOT_TOKEN: str = ""
    # Администраторы (через запятую). Видят /admin, могут выдавать доступ.
    ADMIN_IDS: str = ""
    # Доверенные пользователи сразу (через запятую)
    ALLOWED_USERS: str = ""
    # Контакт, который видит посторонний в закрытом режиме
    CONTACT: str = ""

    # Прокси для запросов к Авито (через запятую): http://user:pass@host:port
    PROXIES: str = ""
    # Прокси для Telegram API (если Telegram заблокирован у хостера)
    BOT_PROXY: str = ""
    # Свой адрес Bot API (локальный telegram-bot-api или зеркало), например http://localhost:8081
    BOT_API_URL: str = ""

    # http — быстрые запросы с отпечатком Chrome (мало памяти);
    # browser — настоящий Chromium (Playwright); auto — http, а при блокировке браузер.
    FETCH_MODE: str = "auto"
    CHROMIUM_PATH: str = ""
    BROWSER_HEADLESS: bool = True

    # Веб-адрес бота — на нём открывается приложение. BotHost передаёт DOMAIN и PORT сам, если включён домен.
    DOMAIN: str = ""
    WEBAPP_URL: str = ""
    PORT: str = ""

    DATA_DIR: str = "data"
    DATABASE_URL: str = ""
    TIMEZONE: str = "Europe/Moscow"

    DEFAULT_INTERVAL: int = 300
    MIN_INTERVAL: int = 120
    MAX_SEARCHES_PER_USER: int = 10
    # Минимальная пауза между любыми двумя запросами к Авито (сек.)
    REQUEST_GAP: float = 4.0
    # Сколько поисков проверять одновременно
    MAX_PARALLEL_FETCH: int = 2
    # Объявления старше этого (по дате на Авито) не считаются новыми — отсекает поднятые/VIP
    MAX_ITEM_AGE_HOURS: int = 24
    # Сколько дней хранить просмотренные объявления
    KEEP_ITEMS_DAYS: int = 30

    @cached_property
    def admin_ids(self) -> set[int]:
        return _split_ids(self.ADMIN_IDS)

    @cached_property
    def allowed_ids(self) -> set[int]:
        return _split_ids(self.ALLOWED_USERS)

    @cached_property
    def proxies(self) -> list[str]:
        from .runtime import parse_proxy_lines  # те же форматы, что и в боте
        return parse_proxy_lines(self.PROXIES)[0]

    @cached_property
    def app_url(self) -> str:
        """Адрес приложения; пусто — приложение выключено. Telegram открывает только https с обычным доменом."""
        raw = (self.WEBAPP_URL or self.DOMAIN).strip().rstrip("/")
        url = raw if "://" in raw else f"https://{raw}"
        return f"{url}/" if re.fullmatch(r"https://(?:[a-z0-9-]+\.)+[a-z0-9-]{2,}(?::\d+)?(?:/[\w./-]*)?", url, re.I) else ""

    @cached_property
    def port(self) -> int:
        """Порт веб-сервера; 0 — сервер не нужен."""
        if self.PORT.strip().isdigit() and 0 < int(self.PORT) < 65536:
            return int(self.PORT)
        return 3000 if self.app_url else 0

    @cached_property
    def tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.TIMEZONE)
        except Exception:
            return ZoneInfo("UTC")

    @cached_property
    def data_path(self) -> Path:
        p = Path(self.DATA_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @cached_property
    def database_url(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        return f"sqlite+aiosqlite:///{(self.data_path / 'avito.sqlite3').as_posix()}"


settings = Settings()
