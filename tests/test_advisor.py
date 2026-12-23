"""💡 Советчик: когда заговорить, что предложить, честно ли посчитано, можно ли вернуть."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from avitobot import advice, advisor
from avitobot.analysis.junk import RULES
from avitobot.avito.parser import Listing
from avitobot.db import repo
from avitobot.db.models import Item
from avitobot.db.session import session

from .fixtures import card, search_page
from .test_bot import buttons, cb_update, env, msg_update  # noqa: F811, F401 — env нужен как фикстура
from .test_web import web  # noqa: F401

URL = "https://www.avito.ru/moskva/telefony?q=iphone+13&s=104"
SHOP = "Магазин техники, рассрочка, trade-in, все цвета в наличии, гарантия 12 месяцев"
GOOD = "Состояние отличное, коробка, чек, один владелец"


async def search(days: float = 6, **kw) -> int:
    s = await repo.create_search(1, "iPhone 13", kw.pop("url", URL), 300, initialized=True, **kw)
    await repo.update_search(s.id, created_at=repo.utcnow() - timedelta(days=days), checks=2000, last_ok_at=repo.utcnow(), last_count=40)
    return s.id


async def put(sid: int, n: int, text: str = GOOD, reason: str = "", hours: float = 10, start: int = 100, price: int = 40000, **kw) -> None:
    found = [Listing(str(k), f"iPhone 13 128 ГБ №{k}", f"https://www.avito.ru/moskva/telefony/x_{k}", price + (k - start) * 300,
                     description=text, image_url="https://x/1.jpg", **kw) for k in range(start, start + n)]
    await repo.add_items(sid, found, notified=not reason, reasons={l.item_id: reason for l in found} if reason else None)
    async with session() as s:
        for l in found:
            item = await s.get(Item, (await repo.known_items(sid, [l.item_id]))[l.item_id].id)
            item.first_seen = repo.utcnow() - timedelta(hours=hours)
        await s.commit()


async def think(sid: int, cfg):
    return await advisor.think(await repo.get_search(sid), await repo.get_user(1), cfg)


@pytest.fixture
async def user(db):
    return await repo.get_or_create_user(1, "u", "Хозяин", True)


SHOPS = f"🧹 {RULES['shops'].reason}"


async def test_silent_because_of_shops(user, cfg):
    sid = await search()
    await put(sid, 9, SHOP, SHOPS, seller_type="Компания")
    a = await think(sid, cfg)
    assert a.kind == "silent" and "было 9" in a.text and "магазин / перекуп (9)" in a.text
    assert [(f.do, f.v, f.effect) for f in a.fixes] == [("rule_off", "shops", "пришло бы 9")]


async def test_silent_offers_two_best_fixes_with_honest_counts(user, cfg):
    sid = await search(exclude_words="коробка, витрина", max_price=39000)
    await put(sid, 8, GOOD, "стоп-слово «коробка»", price=30000)
    await put(sid, 6, "Просто телефон", "цена выше диапазона", start=300, price=41000)
    await put(sid, 5, SHOP, SHOPS, start=500, price=30000, seller_type="Компания")
    a = await think(sid, cfg)
    assert [(f.do, f.effect) for f in a.fixes] == [("word_off", "пришло бы 8"), ("price", "пришло бы 6")]
    assert a.fixes[1].v == 43000 and a.fixes[0].v == "коробка"


@pytest.mark.parametrize(("field", "value", "reason", "do"), [
    ("min_score", 80, "оценка ниже 80", "score"), ("below_market", 30, "не дешевле рынка", "market"),
    ("include_words", "синий", "нет нужных слов", "words_clear")])
async def test_silent_because_of_other_filters(user, cfg, field, value, reason, do):
    sid = await search(**{field: value})
    await put(sid, 12, GOOD, reason)
    a = await think(sid, cfg)
    assert a and a.fixes[0].do == do, a


async def test_never_suggests_letting_scammers_in(user, cfg):
    sid = await search()
    await put(sid, 12, "Предоплата на карту, я в другом городе, пишите в WhatsApp", f"🧹 {RULES['scam'].reason}")
    assert await think(sid, cfg) is None
    assert not {"scam", "copy", "locked", "broken", "accessory", "docs", "damaged", "cheap"} & set(advisor.SOFT_RULES)


async def test_quiet_when_there_is_nothing_to_say(user, cfg):
    async def case(**kw) -> object:
        sid = await search(kw.pop("days", 6))
        if kw:
            await repo.update_search(sid, **kw)
        await put(sid, 9, SHOP, SHOPS, seller_type="Компания", start=1000 * sid)
        return await think(sid, cfg)
    assert await case() is not None
    assert await case(days=1) is None                                          # только запустили
    assert await case(checks=100) is None                                      # бот почти всё время был выключен
    assert await case(error_streak=2, last_error="403") is None                # дело не в фильтрах
    assert await case(is_active=False) is None and await case(initialized=False) is None
    sid = await search()
    await put(sid, 9, SHOP, SHOPS, seller_type="Компания", start=50000)
    await put(sid, 1, start=60000)
    assert await think(sid, cfg) is None                                       # что-то всё-таки пришло
    few = await search()
    await put(few, 3, SHOP, SHOPS, start=70000)
    assert await think(few, cfg) is None                                       # три отсеянных — не повод


async def test_nothing_new_at_all(user, cfg):
    spec = {"site": "avito", "query": "iphone 13", "city": "tver", "pmax": 40000}
    sid = await search(spec=json.dumps(spec), max_price=40000)
    await repo.update_search(sid, last_count=3)
    a = await think(sid, cfg)
    assert a.kind == "empty" and [(f.do, f.v) for f in a.fixes] == [("price", 46000), ("wide", "")] and "всего 3" in a.text
    await put(sid, 1, SHOP, SHOPS, hours=80)
    assert await think(sid, cfg) is None                                       # четыре дня назад что-то было — ещё подождём


async def test_too_many_notifications(user, cfg):
    sid = await search(junk=json.dumps(["scam"]))
    await put(sid, 60, SHOP, seller_type="Компания")
    await put(sid, 30, GOOD, start=900)
    a = await think(sid, cfg)
    assert a.kind == "noisy" and a.title == "Присылает около 30 в день"
    assert (a.fixes[0].do, a.fixes[0].effect) == ("rule_on", "около 10 в день") and a.fixes[-1].do == "sound"
    assert len(a.fixes) <= 3


# ------------------------------------------------------------------ применить и вернуть

@pytest.mark.parametrize(("fix", "fields"), [
    (("rule_off", "shops"), {}), (("rule_on", "nophoto"), {}), (("market", 10), {"below_market": 10}), (("score", 50), {"min_score": 50}),
    (("word_off", "про"), {"exclude_words": "скол"}), (("words_clear", ""), {"include_words": ""}),
    (("sound", "good"), {"silent": True, "loud_good": True})])
async def test_apply_and_undo(user, cfg, bot, fetcher, fix, fields):
    from avitobot.monitor.service import Monitor
    from avitobot.prefs import search_rules
    monitor = Monitor(bot, fetcher, cfg)
    sid = await search(exclude_words="скол, про", include_words="синий", min_score=80, below_market=30)
    s = await repo.get_search(sid)
    before = {name: getattr(s, name) for name in advice.BEFORE}
    rules = search_rules(s, user, cfg)
    await advisor._save(s, at=advice.now(), kind="silent", title="т", text="т", mark=advice.mark(s),
                        fixes=[{"do": fix[0], "v": fix[1], "label": "л"}])
    done = await advisor.apply(await repo.get_search(sid), 0, user, monitor)
    now = await repo.get_search(sid)
    assert done.do == fix[0] and {k: getattr(now, k) for k in fields} == fields
    if fix[0].startswith("rule"):
        assert search_rules(now, user, cfg) ^ rules == {fix[1]}
    assert advice.current(now) is None and await advisor.apply(now, 0, user, monitor) is None          # второй раз не сработает
    assert await advisor.undo(now, monitor)
    back = await repo.get_search(sid)
    assert {name: getattr(back, name) for name in advice.BEFORE} == before
    assert not await advisor.undo(back, monitor)


async def test_wider_search_starts_from_a_clean_page(user, cfg, bot, fake_session, fetcher):
    """Расширили цену — выдача другая: запоминаем её молча, а не шлём всё подряд."""
    from avitobot.monitor.service import Monitor
    monitor = Monitor(bot, fetcher, cfg)
    spec = {"site": "avito", "query": "iphone 13", "city": "tver", "pmax": 40000, "stop": []}
    sid = await search(spec=json.dumps(spec), max_price=40000)
    await repo.update_search(sid, last_count=0)
    s = await repo.get_search(sid)
    assert await advisor.offer(s, user, cfg)
    s = await repo.get_search(sid)
    from avitobot.actions import draft_of
    from avitobot.bot import wizard_logic as W
    wide = W.build_url({**draft_of(s), "pmax": 46000})
    fetcher.pages[wide] = search_page([card(str(i), "iPhone 13", 45000) for i in range(100, 112)])
    await advisor.apply(s, 0, user, monitor)
    await monitor.stop() if monitor._task else [await t for t in list(monitor._bg)]
    now = await repo.get_search(sid)
    assert (now.url, now.max_price, now.initialized) == (wide, 46000, True) and not fake_session.calls
    assert await advisor.undo(now, monitor)
    now = await repo.get_search(sid)
    assert now.max_price == 40000 and not now.initialized
    [t.cancel() for t in list(monitor._bg)]


async def test_advice_expires_when_filters_change(user, cfg):
    sid = await search()
    await put(sid, 9, SHOP, SHOPS, seller_type="Компания")
    assert await advisor.offer(await repo.get_search(sid), user, cfg)
    assert advice.current(await repo.get_search(sid))
    assert await advisor.offer(await repo.get_search(sid), user, cfg) is None              # две недели не повторяем
    await repo.update_search(sid, min_score=50)
    assert advice.current(await repo.get_search(sid)) is None
    await repo.update_search(sid, advice="{битый json")
    assert advice.current(await repo.get_search(sid)) is None


# ------------------------------------------------------------------ в чате и в приложении

async def test_advice_in_chat(env, cfg, monkeypatch):  # noqa: F811
    send, s, fetcher, monitor = env
    await send(msg_update("/start"))
    sid = await search()
    await put(sid, 9, SHOP, SHOPS, seller_type="Компания")
    clock = datetime(2026, 5, 5, 9)
    monkeypatch.setattr(type(monitor), "now_local", lambda self: clock)
    s.clear()
    await monitor.send_advice()
    assert not s.calls                                                         # утром не беспокоим
    clock = datetime(2026, 5, 5, 13)
    await monitor.send_advice()
    await monitor.send_advice()
    sent = s.sent("SendMessage")
    assert len(sent) == 1 and "молчит уже три дня" in sent[0]["text"] and sent[0]["disable_notification"]
    kb = buttons(sent[0])
    assert kb[0]["text"] == "✨ Присылать и магазины: пришло бы 9"
    s.clear()
    await send(cb_update(f"se:open:{sid}:0"))
    assert "Молчит уже три дня" in s.texts()[-1]                               # совет виден и в карточке
    s.clear()
    await send(cb_update(kb[0]["callback_data"]))
    done = s.sent("EditMessageText")[-1]
    assert "поменял" in done["text"] and any("Вернуть" in b["text"] for b in buttons(done))
    await send(cb_update(kb[0]["callback_data"]))
    assert "устарел" in s.sent("AnswerCallbackQuery")[-1]["text"]
    await send(cb_update(f"se:advundo:{sid}:0"))
    assert (await repo.get_search(sid)).junk == ""


async def test_never_again(env, cfg):  # noqa: F811
    send, s, fetcher, monitor = env
    await send(msg_update("/start"))
    sid = await search()
    await put(sid, 9, SHOP, SHOPS, seller_type="Компания")
    user = await repo.get_user(1)
    await advisor.offer(await repo.get_search(sid), user, cfg)
    await send(cb_update(f"se:advoff:{sid}:0"))
    assert "больше не обсуждаем" in s.texts()[-1]
    old = json.loads((await repo.get_search(sid)).advice)
    await repo.update_search(sid, advice=json.dumps({**old, "at": 0}))
    assert await advisor.offer(await repo.get_search(sid), user, cfg) is None


async def test_advice_in_app(web, cfg):  # noqa: F811
    sid = await search()
    await put(sid, 9, SHOP, SHOPS, seller_type="Компания")
    assert (await web("GET", f"searches/{sid}"))["advice"] is None
    await advisor.offer(await repo.get_search(sid), await repo.get_user(1), cfg)
    full = await web("GET", f"searches/{sid}")
    assert full["tip"] and full["advice"]["fixes"] == [{"label": "Присылать и магазины", "effect": "пришло бы 9"}]
    for bad in (None, True, "x", 1.5, [0]):
        await web("POST", f"searches/{sid}/advice", {"do": bad}, status=400)
    await web("POST", f"searches/{sid}/advice", {"do": 5}, status=409)
    await web("POST", f"searches/{sid}/advice", {"do": 0}, user=2, status=404)
    after = await web("POST", f"searches/{sid}/advice", {"do": 0})
    assert after["advice"] is None and "shops" not in after["rules"]
    assert "shops" in (await web("POST", f"searches/{sid}/advice", {"do": "undo"}))["rules"]
    await web("POST", f"searches/{sid}/advice", {"do": "undo"}, status=409)
    await web("POST", f"searches/{sid}/advice", {"do": "never"})
    assert advice.stored(await repo.get_search(sid))["off"]
