"""Человек меняет настройки прямо во время проверки или пока уведомления ждут утра: действует то, что он выбрал последним."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from avitobot.avito.parser import BlockedError
from avitobot.db import repo
from avitobot.monitor.service import Note

from .fixtures import ITEM_PAGE, card
from .test_smart import URL, A, fast, item_page, start  # noqa: F401  (fast — фикстура без пауз)

LOTS = [card(str(i), f"iPhone 13 128 №{i}", 40000 + i * 100) for i in range(21, 26)]


async def meddle(m, fetcher, monkeypatch, action, after: int = 1):
    """Выполняет action, когда бот откроет объявление номер after."""
    real, opened = m.load_full, []

    async def load(url, patient=False):
        opened.append(url)
        if len(opened) == after:
            await action()
        return await real(url, patient)
    monkeypatch.setattr(m, "load_full", load)


@pytest.mark.parametrize(("fields", "left"), [
    ({"exclude_words": "№24, №25"}, 3), ({"max_price": 42250}, 2), ({"is_active": False}, 0), ({"min_score": 100}, 0),
    ({"include_words": "№23"}, 1)])
async def test_new_filters_work_at_once(db, bot, fake_session, fetcher, cfg, monkeypatch, fields, left):
    m, sid, check = await start(cfg, bot, fetcher)
    for i in range(21, 26):
        fetcher.pages[f"{A}{i}"] = ITEM_PAGE.replace("iPhone 13, 128 ГБ", f"iPhone 13, №{i}").replace("45000", str(40000 + i * 100))
    fake_session.clear()
    await meddle(m, fetcher, monkeypatch, lambda: repo.update_search(sid, **fields))
    await check(LOTS)
    assert len(fake_session.sent("SendPhoto")) == left


async def test_seller_blocked_on_the_first_card_does_not_come_again(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    for i in range(21, 25):                               # столько бот открывает за одну проверку
        fetcher.pages[f"{A}{i}"] = item_page(f"Продаю телефон номер {i}, всё работает.", "abcdef12345" if i % 2 else "fedcba54321")
    fake_session.clear()
    await meddle(m, fetcher, monkeypatch, lambda: repo.block_seller(1, "u:abcdef12345", "Иван"), after=2)
    await check(LOTS[:4])
    texts = [d["caption"] for d in fake_session.sent("SendPhoto")]
    assert sum("№22" in t or "№24" in t for t in texts) == 2 and len(texts) <= 3


async def test_pause_stops_price_drops_too(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher, first=[card(str(i), f"iPhone 13 128 №{i}", 50000) for i in range(1, 4)])
    fake_session.clear()
    await meddle(m, fetcher, monkeypatch, lambda: repo.update_search(sid, is_active=False))
    cheap = [card(str(i), f"iPhone 13 128 №{i}", 40000) for i in range(1, 4)]
    await check([card("21", "iPhone 13 128 новый", 45000), *cheap])
    assert not fake_session.sent()
    await repo.update_search(sid, is_active=True)
    await check([card("21", "iPhone 13 128 новый", 45000), *cheap])                # запустили снова — ничего не потеряно
    got = [d["caption"] for d in fake_session.sent("SendPhoto")]
    assert sum("📉" in t for t in got) == 3 and sum("🆕" in t for t in got) == 1


@pytest.mark.parametrize("count", [3, 9])
async def test_what_waits_for_morning_obeys_new_wishes(db, bot, fake_session, fetcher, cfg, monkeypatch, count):
    """И в карточках (до пяти), и в общей сводке."""
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 45000)])
    await repo.update_user(1, quiet_from=23, quiet_to=8)
    monkeypatch.setattr(m, "now_local", lambda: datetime(2026, 5, 5, 3, 0))
    await check([card(str(i), f"iPhone 13 128 №{i}", 40000 + i * 100) for i in range(31, 31 + count)])
    fake_session.clear()
    await repo.hide_item(1, "31")
    await repo.update_search(sid, exclude_words="№32")
    monkeypatch.setattr(m, "now_local", lambda: datetime(2026, 5, 5, 9, 0))
    await m.flush_pending()
    out = " ".join([*fake_session.texts(), *(d["caption"] for d in fake_session.sent("SendPhoto"))])
    assert "№31" not in out and "№32" not in out and "№33" in out
    fake_session.clear()
    await m.flush_pending()
    assert not fake_session.sent()


async def test_nothing_left_by_morning_means_silence(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 45000)])
    await repo.update_user(1, quiet_from=23, quiet_to=8)
    monkeypatch.setattr(m, "now_local", lambda: datetime(2026, 5, 5, 3, 0))
    await check([card(str(i), f"iPhone 13 128 №{i}", 40000 + i * 100) for i in range(31, 40)])
    fake_session.clear()
    await repo.update_search(sid, max_price=1000)
    monkeypatch.setattr(m, "now_local", lambda: datetime(2026, 5, 5, 9, 0))
    await m.flush_pending()
    assert not fake_session.sent() and not await repo.users_with_pending()



# --------------------------------------------------------------- бот говорит о своих делах

def at(monkeypatch, m, hour):
    monkeypatch.setattr(m, "now_local", lambda: datetime(2026, 5, 5, hour, 0))


@pytest.fixture
async def night(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 45000)])
    await repo.update_user(1, quiet_from=23, quiet_to=8)
    at(monkeypatch, m, 3)
    fake_session.clear()
    good = fetcher.pages[URL]
    return m, sid, check, good


async def test_troubles_wait_for_morning(night, fake_session, fetcher, monkeypatch):
    m, sid, check, good = night
    fetcher.error = ConnectionError("нет сети")
    for _ in range(6):
        await check()
    await m.tell_waiting()
    assert not fake_session.texts()
    at(monkeypatch, m, 9)
    await m.tell_waiting()
    await m.tell_waiting()
    assert len(fake_session.texts()) == 1 and "5 раз подряд" in fake_session.texts()[0]


async def test_trouble_that_passed_by_morning_is_not_mentioned(night, fake_session, fetcher, monkeypatch):
    m, sid, check, good = night
    fetcher.error = ConnectionError("нет сети")
    for _ in range(6):
        await check()
    m._shut["avito"] = (datetime.now() - timedelta(hours=3), datetime.now())
    fetcher.error = BlockedError("ограничен")
    await check()
    assert set(m._notes) == {f"fail:{sid}", "shut:avito:1"}
    fetcher.error = None
    await check()
    at(monkeypatch, m, 9)
    await m.tell_waiting()
    assert not fake_session.texts() and not m._notes


async def test_answer_to_a_person_comes_at_night_too(night, fake_session, fetcher):
    """Отслеживание создали в час ночи — человек не спит и ждёт ответа."""
    m, *_ = night
    s = await repo.create_search(1, "ночной", URL + "&d=1", 300)
    fetcher.pages[s.url] = fetcher.pages[URL]
    await m.check(s)
    assert len(fake_session.texts()) == 1 and "запомнил" in fake_session.texts()[0]


async def test_note_survives_telegram_outage(night, fake_session, monkeypatch):
    m, *_ = night
    at(monkeypatch, m, 12)
    real = m._send_text

    async def broken(*_, **__):
        raise ConnectionError("нет связи")
    monkeypatch.setattr(m, "_send_text", broken)
    await m.tell("x", Note(1, "важное"))
    assert "x" in m._notes
    monkeypatch.setattr(m, "_send_text", real)
    await m.tell_waiting()
    assert fake_session.texts() == ["важное"] and not m._notes


async def test_one_item_one_message_in_the_morning(night, fake_session, fetcher, monkeypatch):
    m, sid, check, good = night
    await check([card("1", "iPhone 13 128", 45000), card("2", "iPhone 13 128 синий", 50000)])
    await check([card("1", "iPhone 13 128", 40000), card("2", "iPhone 13 128 синий", 44000)])      # второе и нашлось, и подешевело
    await check([card("1", "iPhone 13 128", 35000), card("2", "iPhone 13 128 синий", 40000)])
    assert len(await repo.list_pending(1)) >= 4
    at(monkeypatch, m, 9)
    await m.flush_pending()
    got = [d["caption"] for d in fake_session.sent("SendPhoto")]
    assert len(got) == 2 and not await repo.list_pending(1)
    assert sum("🆕" in t and "40 000" in t for t in got) == 1 and sum("📉" in t and "45 000" in t and "35 000" in t for t in got) == 1


async def test_price_that_went_back_is_not_a_drop(night, fake_session, monkeypatch):
    m, sid, check, good = night
    await check([card("1", "iPhone 13 128", 40000)])
    await check([card("1", "iPhone 13 128", 47000)])
    at(monkeypatch, m, 9)
    await m.flush_pending()
    assert not fake_session.sent() and not await repo.list_pending(1)
