from __future__ import annotations

import asyncio
import hashlib
import hmac
import itertools
import json
import re
import time
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import TelegramMethod
from aiogram.types import Chat, Message, User

from avitobot.config import Settings
from avitobot.db import session as db_session


def init_data(token: str, user_id: int, name: str = "Гость", age: int = 0) -> str:
    """Подпись, как её делает Telegram: https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
    data = {"auth_date": str(int(time.time()) - age), "query_id": "demo",
            "user": json.dumps({"id": user_id, "first_name": name}, ensure_ascii=False, separators=(",", ":"))}
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    return urlencode({**data, "hash": hmac.new(key, check.encode(), hashlib.sha256).hexdigest()})


class FakeSession(BaseSession):
    """Подменяет Telegram: записывает все вызовы и возвращает правдоподобные ответы."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._ids = itertools.count(100)

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None) -> Any:
        name = type(method).__name__
        params = method.model_dump(exclude_none=True)
        self.calls.append((name, params))
        ret = method.__returning__
        if name == "GetMe":
            return User(id=42, is_bot=True, first_name="Bot", username="test_bot")
        if ret is Message or (isinstance(ret, type) and issubclass(ret, Message)) or name in {
                "SendMessage", "SendPhoto", "EditMessageText"}:
            chat_id = params.get("chat_id", 1)
            return Message(message_id=next(self._ids), date=datetime.now(),
                           chat=Chat(id=chat_id, type="private"),
                           text=params.get("text") or params.get("caption")).as_(bot)
        return True

    async def close(self) -> None:
        pass

    async def stream_content(self, *a, **kw):  # pragma: no cover
        yield b""

    # удобные выборки
    def sent(self, *names: str) -> list[dict[str, Any]]:
        names = names or ("SendMessage", "SendPhoto")
        return [p for n, p in self.calls if n in names]

    def texts(self) -> list[str]:
        return [p.get("text") or p.get("caption") or "" for n, p in self.calls
                if n in {"SendMessage", "SendPhoto", "EditMessageText"}]

    def clear(self) -> None:
        self.calls.clear()


@pytest.fixture
async def db(tmp_path):
    await db_session.init_db(f"sqlite+aiosqlite:///{tmp_path / 'test.sqlite3'}")
    yield
    # фоновые проверки, которые тест не дождался: оборвать их посреди закрытия соединения — и прогон зависнет
    left = asyncio.all_tasks() - {asyncio.current_task()}
    for t in left:
        if "_terminate" not in getattr(t.get_coro(), "__qualname__", ""):
            t.cancel()
    if left:
        await asyncio.wait(left, timeout=10)
    await db_session.close_db()


@pytest.fixture
def cfg(tmp_path) -> Settings:
    return Settings(BOT_TOKEN="42:TEST", DATA_DIR=str(tmp_path), REQUEST_GAP=0,
                    MIN_INTERVAL=60, DEFAULT_INTERVAL=300, TIMEZONE="Europe/Moscow", _env_file=None)


@pytest.fixture
def fake_session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def bot(fake_session) -> Bot:
    return Bot("42:TEST", session=fake_session, default=DefaultBotProperties(parse_mode="HTML"))


class FakeFetcher:
    """Подменяет Авито: отдаёт заранее заданные страницы."""

    def __init__(self) -> None:
        self.pages: dict[str, str] = {}
        self.error: Exception | None = None
        self.requests: list[str] = []
        self.patient: list[bool] = []
        self.mode = "fake"
        self.stats = {"requests": 0, "ok": 0, "blocked": 0, "errors": 0, "browser": 0, "cache": 0}
        self.last_error = ""
        self.last: dict = {}
        self.roomy = True
        self.browser = SimpleNamespace(available=None)

        class _Pool:
            def summary(self):
                return ["🟢 без прокси"]
        self.pool = _Pool()

    async def get(self, url: str, use_cache: bool = True, patient: bool = False) -> str:
        self.requests.append(url)
        self.patient.append(patient)
        if self.error:
            raise self.error
        if url not in self.pages:
            if re.search(r"_\d+$|/\d+\.html$", url):      # страницы объявлений тесты задают явно; остальные «не открылись»
                raise ConnectionError("нет сети")
            raise LookupError("Страница не найдена (404)")
        return self.pages[url]

    async def close(self) -> None:
        pass


@pytest.fixture
def fetcher() -> FakeFetcher:
    return FakeFetcher()
