"""💾 Копия бота: хостинг стёр диск — бот поднимается сам; чужой не становится владельцем; битый файл ничего не портит."""
from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BotCommand, Chat, Document, File, Message, Update, User
from sqlalchemy.exc import DatabaseError

from avitobot.app import build_dispatcher
from avitobot.db import repo
from avitobot.db import session as dbs
from avitobot.monitor.service import Monitor
from avitobot.runtime import Runtime
from avitobot.vault import BadBackup, Mark, Vault, inspect, shrink, unpack

from .conftest import FakeSession

OWNER, STRANGER = 111, 999


class Cloud(FakeSession):
    """Telegram, который помнит файлы, сообщения и списки команд — как настоящий."""

    def __init__(self) -> None:
        super().__init__()
        self.files: dict[str, bytes] = {}
        self.commands: dict[tuple, list[BotCommand]] = {}
        self.gone: set[int] = set()
        self.broken = 0

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if name in {"SendDocument", "EditMessageMedia"}:
            self.calls.append((name, {"chat_id": method.chat_id}))
            doc = method.document if name == "SendDocument" else method.media.media
            mid = next(self._ids) if name == "SendDocument" else method.message_id
            if mid in self.gone:
                raise TelegramBadRequest(method=method, message="message to edit not found")
            fid = f"BQACAgIAAxk-{len(self.files)}_x"
            self.files[fid] = doc.data
            return Message(message_id=mid, date=0, chat=Chat(id=method.chat_id, type="private"),
                           document=Document(file_id=fid, file_unique_id="u", file_name=doc.filename)).as_(bot)
        if name == "SetMyCommands":
            self.commands[(getattr(method.scope, "type", None), method.language_code)] = method.commands
            return True
        if name == "GetMyCommands":
            return self.commands.get((getattr(method.scope, "type", None), method.language_code), [])
        if name == "GetFile":
            if self.broken:
                self.broken -= 1
                raise ConnectionError("сеть")
            return File(file_id=method.file_id, file_unique_id="u", file_path=method.file_id)
        return await super().make_request(bot, method, timeout)

    async def stream_content(self, url, *a, **kw):
        yield self.files[url.rsplit("/", 1)[1]]


@pytest.fixture
def fake_session() -> Cloud:
    return Cloud()


@pytest.fixture
def boot(bot, fetcher, cfg):
    """Запуск бота, как в app.run: сначала пробуем подняться из копии."""
    async def start():
        rt = Runtime(cfg)
        await rt.load()
        monitor = Monitor(bot, fetcher, cfg)
        vault = Vault(bot, rt, monitor)
        rt.on_owner = vault.owner_claimed
        info = await vault.wake()
        return SimpleNamespace(rt=rt, vault=vault, monitor=monitor, info=info, dp=build_dispatcher(cfg, monitor, rt, vault))
    return start


async def wipe(tmp_path: Path) -> None:
    """Хостинг пересоздал диск."""
    url = dbs.engine.url.render_as_string(hide_password=False)
    await dbs.close_db()
    for f in tmp_path.glob("test.sqlite3*"):
        f.unlink()
    await dbs.init_db(url)


async def fill() -> None:
    await repo.get_or_create_user(OWNER, "own", "Хозяин", True)
    s = await repo.create_search(OWNER, "iphone 13", "https://www.avito.ru/all?q=iphone+13", 300)
    await repo.update_search(s.id, exclude_words="копия")
    await repo.add_favorite(OWNER, "123", "iPhone 13", "https://www.avito.ru/x_123", 40000)


def say(uid: int, text: str = "/start", **kw) -> Update:
    return Update(update_id=1, message=Message(message_id=5, date=0, chat=Chat(id=uid, type="private"), text=text or None,
                                               from_user=User(id=uid, is_bot=False, first_name="Имя"), **kw))


async def test_wiped_disk_comes_back_by_itself(db, bot, boot, fake_session, tmp_path):
    a = await boot()
    await a.dp.feed_update(bot, say(OWNER))
    await a.rt.set_proxies(["http://1.2.3.4:8000"])
    await fill()
    assert await a.vault.due()
    await a.vault.tick()
    assert not await a.vault.due()                                   # только что сохранили

    await wipe(tmp_path)
    fake_session.clear()
    b = await boot()
    assert (b.info.searches, b.info.deals) == (1, 1)
    assert b.rt.owner_id == OWNER and b.rt.is_admin(OWNER) and b.rt.proxies == ["http://1.2.3.4:8000"]
    s = (await repo.list_searches(OWNER))[0]
    assert (s.name, s.exclude_words) == ("iphone 13", "копия")
    assert any("Я снова в строю" in t for t in fake_session.texts())
    # следующая копия обновляет то же сообщение, а не шлёт новое
    await repo.update_search(s.id, name="другое имя")
    assert await b.vault.save()
    assert not fake_session.sent("SendDocument") and fake_session.sent("EditMessageMedia")


async def test_stranger_does_not_become_owner_after_wipe(db, bot, boot, fake_session, tmp_path):
    a = await boot()
    await a.dp.feed_update(bot, say(OWNER))                          # владелец есть, но сохранять было нечего
    await wipe(tmp_path)
    b = await boot()
    await b.dp.feed_update(bot, say(STRANGER))
    assert b.rt.owner_id is None and not b.rt.is_admin(STRANGER)
    assert f"ADMIN_IDS={STRANGER}" in fake_session.texts()[-1]
    await b.dp.feed_update(bot, say(OWNER))
    assert b.rt.owner_id == OWNER


async def test_download_failed_at_start_then_owner_writes(db, bot, boot, fake_session, tmp_path, monkeypatch):
    async def no_wait(_):
        return None
    a = await boot()
    await a.dp.feed_update(bot, say(OWNER))
    await fill()
    await a.vault.save()
    await wipe(tmp_path)
    monkeypatch.setattr("avitobot.vault.asyncio.sleep", no_wait)
    fake_session.broken = 3
    b = await boot()
    assert b.info is None and b.rt.owner_id is None
    await b.dp.feed_update(bot, say(OWNER))
    assert b.rt.owner_id == OWNER and len(await repo.list_searches(OWNER)) == 1


async def test_first_owner_and_no_mark(db, bot, boot):
    a = await boot()
    assert a.info is None
    await a.dp.feed_update(bot, say(STRANGER))
    assert a.rt.owner_id == STRANGER


async def test_deleted_message_is_sent_again(db, bot, boot, fake_session):
    a = await boot()
    await a.dp.feed_update(bot, say(OWNER))
    await fill()
    await a.vault.save()
    fake_session.gone.add((await a.vault.state())["msg"])
    assert await a.vault.save()
    assert len(fake_session.sent("SendDocument")) == 2


async def test_when_to_save(db, bot, boot):
    a = await boot()
    assert not await a.vault.due()                                   # нет владельца
    await a.rt.claim_owner(OWNER)
    assert not await a.vault.due()                                   # нечего сохранять
    await fill()
    await a.vault.save()
    s = (await repo.list_searches(OWNER))[0]
    st = await a.vault.state()

    async def age(minutes: int) -> bool:
        await a.vault._remember(at=st["at"] - minutes * 60)
        return await a.vault.due()
    assert not await age(60)                                         # ничего не менялось
    await repo.update_search(s.id, checks=99, last_count=50)
    assert not await age(60)                                         # обычная проверка — не повод
    await repo.update_search(s.id, max_price=1000)
    assert not await age(2) and await age(6)
    assert await age(60 * 25)
    await a.vault.set_auto(False)
    assert not await age(60 * 25)


async def test_owner_restores_from_file(db, bot, boot, fake_session, tmp_path):
    from avitobot.bot.callbacks import AdmCB
    a = await boot()
    await a.dp.feed_update(bot, say(OWNER))
    await fill()
    data, _ = await a.vault.snapshot()
    fake_session.files["sent"] = data
    s = (await repo.list_searches(OWNER))[0]
    await repo.delete_search(s.id)

    def file(uid, name="avito-bot.sqlite3.gz", fid="sent"):
        return say(uid, "", document=Document(file_id=fid, file_unique_id="u", file_name=name, file_size=100))

    def press(uid, a_, date=1_800_000_000):
        from aiogram.types import CallbackQuery
        msg = Message(message_id=7, date=date, chat=Chat(id=uid, type="private"), text="x")
        return Update(update_id=2, callback_query=CallbackQuery(
            id="1", chat_instance="1", from_user=User(id=uid, is_bot=False, first_name="И"), message=msg, data=AdmCB(action=a_).pack()))
    await a.dp.feed_update(bot, file(OWNER))
    assert "отслеживаний 1, сделок 1" in fake_session.texts()[-1]
    await a.dp.feed_update(bot, press(OWNER, "vrest"))
    assert "Готово" in fake_session.texts()[-1]
    assert len(await repo.list_searches(OWNER)) == 1 and a.rt.owner_id == OWNER
    await a.dp.feed_update(bot, press(OWNER, "vrest"))               # второй раз тем же сообщением
    assert "пришлите его ещё раз" in fake_session.texts()[-1]

    # админ, но не владелец — нельзя: копией он сделал бы владельцем себя
    await repo.get_or_create_user(222, None, "Админ", True)
    await a.rt.set_admin(222, True)
    await a.dp.feed_update(bot, file(222))
    assert "только владелец" in fake_session.texts()[-1]
    # не база
    fake_session.files["bad"] = b"hello"
    await a.dp.feed_update(bot, file(OWNER, "photo.db", "bad"))
    assert "не база бота" in fake_session.texts()[-1]
    for act in ("vault", "vsave", "vauto", "vno"):
        await a.dp.feed_update(bot, press(OWNER, act))
    assert not [t for t in fake_session.texts() if "пошло не так" in t]
    await a.dp.feed_update(bot, press(OWNER, "vault", date=0))       # сообщение стёрто: Telegram не даёт его менять
    assert "недоступно" in fake_session.calls[-1][1]["text"]


def test_bad_files_are_refused(tmp_path):
    out = tmp_path / "in.sqlite3"
    with pytest.raises(BadBackup):
        unpack(b"\x1f\x8bmusor", out)
    with pytest.raises(BadBackup):
        unpack(gzip.compress(b"SQLite format 3\x00" + b"\xff" * 5000), out)
    other = tmp_path / "other.sqlite3"
    con = sqlite3.connect(other)
    con.executescript("CREATE TABLE users(id); CREATE TABLE searches(id, kind); CREATE TABLE items(id); CREATE TABLE kv(key, value);"
                      "CREATE TABLE favorites(id); CREATE TRIGGER t AFTER INSERT ON kv BEGIN DELETE FROM users; END;")
    con.close()
    with pytest.raises(BadBackup):
        inspect(other)


async def test_failed_swap_keeps_old_data(db, tmp_path):
    await fill()
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"SQLite format 3\x00" + b"\x01" * 9000)
    with pytest.raises(DatabaseError):
        await dbs.swap(bad)
    assert len(await repo.list_searches(OWNER)) == 1


async def test_big_base_is_shrunk_to_fit(db, tmp_path):
    import os

    from avitobot.avito.parser import Listing
    await fill()
    s = (await repo.list_searches(OWNER))[0]
    await repo.add_items(s.id, [Listing(str(n), "t", "u", 1, os.urandom(2000).hex()) for n in range(200)], notified=True)
    path = tmp_path / "copy.sqlite3"
    await dbs.backup(path)
    data = shrink(path, 100_000)
    info = unpack(data, tmp_path / "x.sqlite3")
    assert len(data) < 100_000 and info.searches == 1 and info.deals == 1


def test_mark_roundtrip_fits_telegram():
    m = Mark("a" * 16, 2**31, "BQ-_" * 25)
    assert Mark.parse(m.pack()) == m and len(m.pack()) <= 256
    assert Mark.parse("чужое описание") is None and Mark.parse("1..0.x") is None
