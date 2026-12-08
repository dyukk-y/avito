"""Настройки бота из переменных окружения (или файла .env)."""
from __future__ import annotations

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
    # open — ботом может пользоваться любой; private — только админы и те, кому выдали доступ.
    # Пусто = private, если задан ADMIN_IDS, иначе open.
    ACCESS_MODE: str = ""
    # Контакт, который видит посторонний в закрытом режиме
    CONTACT: str = ""

    # Прокси для запросов к Авито (через запятую): http://user:pass@host:port
    PROXIES: str = ""
    # Прокси для Telegram API (если Telegram заблокирован у хостера)
    BOT_PROXY: str = ""

    # http — быстрые запросы с отпечатком Chrome (мало памяти);
    # browser — настоящий Chromium (Playwright); auto — http, а при блокировке браузер.
    FETCH_MODE: str = "auto"
    CHROMIUM_PATH: str = ""
    BROWSER_HEADLESS: bool = True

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
    def is_private(self) -> bool:
        mode = self.ACCESS_MODE.strip().lower()
        if mode in {"open", "public"}:
            return False
        if mode == "private":
            return True
        return bool(self.admin_ids)

    @cached_property
    def proxies(self) -> list[str]:
        return [p.strip() for p in self.PROXIES.replace("\n", ",").split(",") if p.strip()]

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
