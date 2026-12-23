"""💾 Копия бота в чате владельца.

Бесплатные хостинги стирают диск при перезапуске: пропадают отслеживания и сделки, а владельцем становится первый, кто
напишет боту. Поэтому база сама сохраняется файлом в чат владельца — одно сообщение, которое бот тихо обновляет.

Где искать копию на чистом диске, бот узнаёт у самого Telegram: список команд бота можно задать отдельно для каждого языка,
и в списке для языка, которым никто не пользуется, лежит метка — отпечаток владельца и номер файла. Номер бесполезен без
токена этого бота. Так что для восстановления хватает одного токена.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import sqlite3
import tempfile
import zlib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import BotCommand, BotCommandScopeAllChatAdministrators, BufferedInputFile, InputMediaDocument, Message
from sqlalchemy import text

from .db import repo
from .db import session as dbs
from .db.models import Base
from .runtime import Runtime

log = logging.getLogger(__name__)

NAME = "avito-bot.sqlite3.gz"
UPLOAD_LIMIT = 19 * 1024 * 1024              # больше 20 МБ Telegram боту обратно не отдаст
UNPACKED_LIMIT = 400 * 1024 * 1024
EVERY = timedelta(seconds=60)
AFTER_EDIT = timedelta(minutes=5)            # поменяли отслеживание или сделку
AFTER_ITEMS = timedelta(minutes=30)          # пришли новые объявления: без них бот прислал бы их ещё раз
AT_LEAST = timedelta(hours=24)
LANG, SCOPE = "vo", BotCommandScopeAllChatAdministrators()
CAPTION = ("💾 <b>Копия бота</b> от {at}\nОтслеживаний {searches}, сделок {deals}.\n\nОбновляю её здесь же, без новых сообщений. "
           "Если хостинг сотрёт данные, подниму всё из неё сам.\n<i>Внутри заметки и пароли от прокси: никому не пересылайте.</i>")
# что меняется само по себе при каждой проверке — не повод делать новую копию
VOLATILE = {"users": {"username", "full_name", "is_blocked_bot", "digest_last", "created_at"},
            "searches": {"junk_total", "scope_at", "created_at", "initialized", "next_check_at", "last_check_at", "last_ok_at",
                         "last_error", "error_streak", "checks", "found", "last_count"},
            "favorites": {"checked_at"}}
WATCHED = ("users", "searches", "favorites", "templates", "blocked_sellers", "hidden", "kv")


class BadBackup(Exception):
    """Файл — не копия этого бота."""


@dataclass
class Info:
    """Что лежит в копии."""
    searches: int
    deals: int
    users: int
    at: datetime | None = None               # UTC, когда сделана


@dataclass
class Mark:
    owner: str
    message: int = 0
    file: str = ""

    def pack(self) -> str:
        return f"1.{self.owner}.{self.message}.{self.file}"

    @classmethod
    def parse(cls, raw: str) -> Mark | None:
        parts = raw.split(".", 3)
        if len(parts) != 4 or parts[0] != "1" or not parts[1] or not parts[2].isdigit():
            return None
        return cls(parts[1], int(parts[2]), parts[3])


# ------------------------------------------------------------------ файл копии

def inspect(path: Path) -> Info:
    """Проверяет, что файл — целая база этого бота, и говорит, что в ней."""
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)) as con:
            con.execute("PRAGMA trusted_schema=OFF")
            if con.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise BadBackup("файл повреждён")
            kinds = con.execute("SELECT type, name FROM sqlite_master").fetchall()
            if any(t in ("trigger", "view") for t, _ in kinds) or not {"users", "searches", "items", "kv"} <= {n for _, n in kinds}:
                raise BadBackup("это не копия этого бота")
            one = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
            saved = con.execute("SELECT value FROM kv WHERE key = 'saved_at'").fetchone()
            return Info(one("SELECT count(*) FROM searches WHERE kind = 'search'"), one("SELECT count(*) FROM favorites"),
                        one("SELECT count(*) FROM users WHERE is_allowed"),
                        datetime.fromtimestamp(int(saved[0]), timezone.utc).replace(tzinfo=None) if saved else None)
    except (sqlite3.Error, ValueError, OverflowError, OSError) as exc:
        raise BadBackup("файл не открывается как база") from exc


def unpack(data: bytes, path: Path) -> Info:
    """Файл из чата (сжатый или обычный) → база на диске."""
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.open(BytesIO(data)) as f:
                data = f.read(UNPACKED_LIMIT + 1)
        except (OSError, EOFError, zlib.error) as exc:
            raise BadBackup("файл повреждён") from exc
    if len(data) > UNPACKED_LIMIT:
        raise BadBackup("файл слишком большой")
    if not data.startswith(b"SQLite format 3\x00"):
        raise BadBackup("это не база бота")
    path.write_bytes(data)
    return inspect(path)


def shrink(path: Path, limit: int = UPLOAD_LIMIT) -> bytes:
    """Сжимает копию. Не помещается — убираем то, что бот снова узнает сам: описания, потом старые объявления."""
    steps = ("", "UPDATE items SET description = '', params = '', is_full = 0",
             "DELETE FROM items WHERE last_seen < datetime('now', '-3 days')",
             "DELETE FROM items")
    data = b""
    for sql in steps:
        if sql:
            with closing(sqlite3.connect(path)) as con:
                con.execute("PRAGMA foreign_keys=ON")
                con.execute(sql)
                con.commit()
                con.execute("VACUUM")
        data = gzip.compress(path.read_bytes(), 6)
        if len(data) <= limit:
            break
    return data


# ------------------------------------------------------------------ хранитель

class Vault:
    def __init__(self, bot: Bot, rt: Runtime, monitor) -> None:
        self.bot, self.rt, self.monitor = bot, rt, monitor
        self.offer: Path | None = None       # присланный файл, который ждёт подтверждения
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._pause_until: datetime | None = None

    # -------------------------------------------------------- состояние

    @property
    def supported(self) -> bool:
        return dbs.db_file() is not None

    async def state(self) -> dict:
        try:
            st = json.loads((await repo.kv_all()).get("vault") or "{}")
        except ValueError:
            st = {}
        return st if isinstance(st, dict) else {}

    async def _remember(self, **fields) -> None:
        await repo.kv_set("vault", json.dumps({**await self.state(), **fields}))

    async def set_auto(self, on: bool) -> None:
        await self._remember(off=not on)

    @staticmethod
    async def signature() -> tuple[str, int]:
        """(отпечаток настроек и сделок, номер последнего объявления)."""
        h = hashlib.sha256()
        async with dbs.session() as s:
            for name in WATCHED:
                skip = VOLATILE.get(name, set())
                table = Base.metadata.tables[name]
                rows = await s.execute(table.select().order_by(*table.primary_key.columns).with_only_columns(
                    *[c for c in table.columns if c.name not in skip]))
                for row in rows:
                    if name != "kv" or row[0] not in ("vault", "saved_at"):
                        h.update(repr(tuple(row)).encode())
            last = (await s.execute(text("SELECT coalesce(max(id), 0) FROM items"))).scalar_one()
        return h.hexdigest()[:16], int(last)

    # -------------------------------------------------------- метка в Telegram

    async def read_mark(self) -> Mark | None:
        got = await self.bot.get_my_commands(scope=SCOPE, language_code=LANG)
        for c in got if isinstance(got, list) else []:
            if c.command == "vault":
                return Mark.parse(c.description)
        return None

    async def _write_mark(self, mark: Mark) -> None:
        await self.bot.set_my_commands([BotCommand(command="vault", description=mark.pack())], scope=SCOPE, language_code=LANG)

    async def owner_claimed(self, user_id: int) -> None:
        """Владелец назначен: запоминаем его и на стороне Telegram, чтобы пустая база не сделала владельцем чужого."""
        try:
            old = await self.read_mark()
            if old is None or old.owner != self.rt.fingerprint(user_id):
                await self._write_mark(Mark(self.rt.fingerprint(user_id)))
            elif old.file and self.supported and await self._empty():        # при запуске копия не скачалась — ещё попытка
                await self._revive(old)
        except Exception as exc:
            log.info("Метка владельца: %s", exc)

    # -------------------------------------------------------- сохранение

    async def snapshot(self) -> tuple[bytes, Info]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "copy.sqlite3"
            await repo.kv_set("saved_at", str(int(datetime.now(timezone.utc).timestamp())))
            await dbs.backup(path)
            info = await asyncio.to_thread(inspect, path)
            return await asyncio.to_thread(shrink, path), info

    async def save(self) -> bool:
        """Обновляет копию в чате владельца. False — сохранить не удалось."""
        chat = self.rt.home_chat
        if chat is None or not self.supported:
            return False
        async with self._lock:
            sig, last = await self.signature()
            data, info = await self.snapshot()
            if len(data) > UPLOAD_LIMIT:
                log.warning("Копия не помещается в сообщение: %d МБ", len(data) >> 20)
                return False
            now = datetime.now(self.rt.settings.tz)
            caption = CAPTION.format(at=f"{now:%d.%m в %H:%M}", searches=info.searches, deals=info.deals)
            file, st = BufferedInputFile(data, NAME), await self.state()
            msg = None
            if st.get("msg") and st.get("chat") == chat:
                try:
                    msg = await self.bot.edit_message_media(InputMediaDocument(media=file, caption=caption, parse_mode="HTML"),
                                                            chat_id=chat, message_id=st["msg"])
                except TelegramBadRequest as exc:                    # сообщение удалили — начнём новое
                    log.info("Прежняя копия недоступна (%s), отправляю новую", exc)
            if not isinstance(msg, Message) or msg.document is None:
                msg = await self.bot.send_document(chat, file, caption=caption, disable_notification=True)
            if not isinstance(msg, Message) or msg.document is None:
                return False
            await self._write_mark(Mark(self.rt.fingerprint(chat), msg.message_id, msg.document.file_id))
            await self._remember(msg=msg.message_id, chat=chat, at=int(datetime.now(timezone.utc).timestamp()), sig=sig, last=last,
                                 size=len(data))
            return True

    async def due(self) -> bool:
        """Пора ли обновить копию."""
        st = await self.state()
        if st.get("off") or self.rt.home_chat is None or not self.supported or await self._empty():
            return False
        age = timedelta(seconds=datetime.now(timezone.utc).timestamp() - st.get("at", 0))
        if age < AFTER_EDIT:
            return False
        sig, last = await self.signature()
        return sig != st.get("sig") or (last != st.get("last") and age >= AFTER_ITEMS) or age >= AT_LEAST

    async def tick(self) -> None:
        now = datetime.now()
        if self._pause_until and now < self._pause_until:
            return
        try:
            if await self.due():
                await self.save()
            self._pause_until = None
        except TelegramForbiddenError:
            self._pause_until = now + timedelta(hours=12)            # владелец остановил бота
        except Exception as exc:
            log.warning("Копия не сохранилась (%s) — повторю позже", exc)
            self._pause_until = now + timedelta(minutes=10)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="vault")

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(EVERY.total_seconds())
            await self.tick()

    async def stop(self) -> None:
        """Перед выключением: всё, что накопилось с прошлой копии. Хостинг ждёт секунд десять, поэтому не дольше шести."""
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            st = await self.state()
            if st.get("off") or await self._empty() or (st.get("sig"), st.get("last")) == await self.signature():
                return
            await asyncio.wait_for(self.save(), timeout=6)
        except Exception as exc:
            log.info("Перед выключением копия не обновилась: %s", exc or type(exc).__name__)

    # -------------------------------------------------------- восстановление

    @staticmethod
    async def _empty() -> bool:
        async with dbs.session() as s:
            return not (await s.execute(text("SELECT (SELECT count(*) FROM searches) + (SELECT count(*) FROM favorites)"))).scalar_one()

    async def wake(self) -> Info | None:
        """При запуске: база пустая, а метка есть — хостинг стёр диск. Возвращаем всё, как было."""
        if not self.supported or self.rt.owner_id is not None or not await self._empty():
            return None
        try:
            mark = await self.read_mark()
        except Exception as exc:
            log.warning("Не удалось узнать, есть ли копия: %s", exc)
            return None
        if mark is None:
            return None
        self.rt.expected_owner = mark.owner
        return await self._revive(mark) if mark.file else None

    async def _revive(self, mark: Mark) -> Info | None:
        for pause in (2, 5, 0):
            try:
                info = await self.fetch(mark.file)
                await self.apply()
                break
            except BadBackup as exc:
                log.error("Копия не годится: %s", exc)
                return None
            except Exception as exc:
                log.warning("Копия не скачалась: %s", exc)
                await asyncio.sleep(pause)
        else:
            return None
        await self._remember(msg=mark.message, chat=self.rt.home_chat, at=int(datetime.now(timezone.utc).timestamp()))
        log.info("База восстановлена из копии: отслеживаний %d, сделок %d", info.searches, info.deals)
        if self.rt.home_chat:
            when = f" от {self.local(info.at)}" if info.at else ""
            try:
                await self.bot.send_message(self.rt.home_chat, f"♻️ <b>Я снова в строю</b>\nХостинг стёр данные бота, поэтому я поднял их "
                                            f"из копии{when}: отслеживаний {info.searches}, сделок {info.deals}. Делать ничего не нужно.")
            except Exception as exc:
                log.info("Сообщение о восстановлении не ушло: %s", exc)
        return info

    def local(self, at: datetime) -> str:
        return at.replace(tzinfo=timezone.utc).astimezone(self.rt.settings.tz).strftime("%d.%m в %H:%M")

    async def fetch(self, file_id: str) -> Info:
        """Скачивает файл из Telegram и проверяет его. Дальше — apply() или discard()."""
        self.discard()
        buf = BytesIO()
        await self.bot.download(file_id, destination=buf)
        path = dbs.db_file().with_name("incoming.sqlite3")
        try:
            info = await asyncio.to_thread(unpack, buf.getvalue(), path)
        except BadBackup:
            path.unlink(missing_ok=True)
            raise
        self.offer = path
        return info

    def discard(self) -> None:
        if self.offer:
            self.offer.unlink(missing_ok=True)
            self.offer = None

    async def apply(self) -> None:
        """Подменяет базу проверенным файлом. Прежняя остаётся рядом под именем *.before."""
        if self.offer is None:
            raise BadBackup("файл уже использован, пришлите его ещё раз")
        path, self.offer = self.offer, None
        async with self._lock:
            running = self.monitor.alive
            await self.monitor.stop()
            try:
                await dbs.swap(path)
                await self.rt.reload()
                self.monitor.shelf.clear()
            finally:
                if running:
                    self.monitor.start()
