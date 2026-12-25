"""Что сайт рассказывает сам: данные страницы объявления, бронь, просмотры, продавец. И как бот ведёт себя, когда не пускают."""
from __future__ import annotations

import io
import json
import time
import zipfile
from datetime import date, datetime, timedelta

import pytest

from avitobot import actions as A
from avitobot import doctor
from avitobot.analysis.bargain import bargain
from avitobot.analysis.facts import new_profile, profile_months, seller_facts, views_text
from avitobot.analysis.text import analyze
from avitobot.avito import state
from avitobot.avito.fetcher import FetchResult, ProxyPool
from avitobot.avito.parser import BlockedError, Listing, RestingError, detect_block, parse_age, parse_item_page, parse_search
from avitobot.db import repo
from avitobot.drom.parser import parse_item_page as parse_drom

from .fixtures import BLOCK_PAGE, DROM_ITEM_PAGE, ITEM_PAGE, card, search_page
from .test_doctor import offer, state_script
from .test_fetcher import OK, make
from .test_smart import URL, fast, start  # noqa: F401  (fast — фикстура без пауз)
from .test_smart import A as ITEM

N = 3_000_000_000


# ------------------------------------------------------------------ страница объявления

def buyer(n: int = 1, own: dict | None = None, **kw) -> dict:
    """Устройство данных — как у настоящей страницы Авито."""
    item = {"id": N + n, "title": "iPhone 13 128 ГБ", "url": f"/moskva/telefony/iphone_{N + n}", "price": 45000,
            "formattedPrice": {"isHasValue": True, "value": 45000, "formatedString": "45 000 ₽"},
            "description": "<p>Продаю свой телефон.</p><p>Аккумулятор 87%&nbsp;<br/>Чек есть</p>", "address": "Москва, Сокол",
            "geo": {"address": "Москва", "coords": {}}, "imageUrls": [{"1280x960": "https://00.img.avito.st/image/1/a.jpg"}],
            "sortFormatedDate": "10 дней назад", "isActive": True, "isClosed": False, "isExpired": False}
    return {"item": item | (own or {}), "closedItem": False, "isCompany": False,
            "paramsBlock": {"items": [{"title": "Состояние", "description": "Отличное"}, {"title": "Память:", "description": "128 ГБ"}]},
            "viewStat": {"totalViews": 1240, "todayViews": 32},
            "seller": {"name": "Марина", "isCompany": False, "labels": {"nominative": "Частное лицо"},
                       "replyTimeText": "Отвечает около часа", "tenureSince": "На Авито с марта 2015"},
            "publicProfile": {"link": "/user/abcdef123456/profile?src=item"},
            "rating": {"scoreFloat": 4.9, "summary": "25 отзывов"}} | kw


def routed(b: dict, how: str = "parse") -> str:
    data = {"loaderData": {"catalog-or-main-or-item": {"buyerItem": b, "similarItems": [offer(77)]}}}
    raw = json.dumps(data, ensure_ascii=False)
    script = {"parse": f"window.__staticRouterHydrationData = JSON.parse({json.dumps(raw)});",
              "object": f"window.__initialData__ = {raw}; window.x = 1;",
              "single": "window.__initialData__ = '" + raw.replace("\\", "\\\\").replace("'", "\\'") + "';"}[how]
    return f"<!DOCTYPE html><html><head></head><body><div id='app'></div><script>{script}</script></body></html>"


@pytest.mark.parametrize("how", ["parse", "object", "single"])
def test_item_is_read_from_page_data(how):
    """Вёрстки, которую мы знаем, на странице нет совсем — всё берём из данных."""
    page = routed(buyer(own={"title": "iPhone 13 'мини' \"128\""}), how)
    l = parse_item_page(page, f"https://www.avito.ru/moskva/telefony/iphone_{N + 1}")
    assert l.title == "iPhone 13 'мини' \"128\"" and l.price == 45000 and l.item_id == str(N + 1)
    assert l.description.split("\n") == ["Продаю свой телефон.", "Аккумулятор 87%", "Чек есть"]
    assert l.params == {"Состояние": "Отличное", "Память": "128 ГБ"} and l.address == "Москва, Сокол"
    assert (l.seller, l.seller_type, l.seller_rating, l.seller_id) == ("Марина", "Частное лицо", "4,9 (25 отзывов)", "u:abcdef123456")
    assert (l.views, l.views_today, l.views_days) == (1240, 32, 10)
    assert l.seller_since == "марта 2015" and l.seller_reply == "Отвечает около часа"
    assert l.images == ["https://00.img.avito.st/image/1/a.jpg"] and l.image_url == l.images[0]
    assert l.closed is False and l.reserved is None and l.is_full


def test_odd_values_do_not_break_the_page():
    """Сайт прислал не то, что обычно: читаем остальное."""
    page = routed(buyer(own={"title": "iPhone 13 \ud83d", "price": "дорого", "imageUrls": {"a": 1}}, isCompany={"a": 1},
                        seller={"name": ["x"], "isCompany": None, "labels": "нет"}, viewStat=[], rating={"scoreFloat": "пять"}))
    l = parse_item_page(page, f"https://www.avito.ru/moskva/telefony/iphone_{N + 1}")
    assert l.title == "iPhone 13" and l.seller == l.seller_type == l.seller_rating == "" and l.views is None
    found = parse_search(page_of(offer(1, description="<p>Экран цел</p><p>Чек\ud83d</p>"), offer(2, description={"a": 1})))
    assert [x.description for x in found] == ["Экран цел Чек", ""]


def test_markup_wins_and_data_fills_the_gaps():
    page = ITEM_PAGE.replace("</body>", routed(buyer(own={"title": "Другое", "description": "Другое"})) + "</body>")
    l = parse_item_page(page.replace('data-marker="seller-info/score"', "x"), f"https://www.avito.ru/x/iphone_{N + 1}")
    assert l.title.startswith("iPhone 13, 128") and "пользовался аккуратно" in l.description and l.seller == "Иван"
    assert l.seller_rating == "4,9 (25 отзывов)" and l.views == 1240


def test_data_of_another_item_is_not_mixed_in():
    """На странице лежат и данные похожих объявлений: берём только своё."""
    l = parse_item_page(ITEM_PAGE.replace("</body>", routed(buyer(5)) + "</body>"), f"https://www.avito.ru/x/iphone_{N + 1}")
    assert l.views is None and l.seller_since == ""


@pytest.mark.parametrize(("own", "extra", "closed"), [
    ({}, {}, False), ({"isClosed": True}, {}, True), ({"isExpired": True}, {}, True), ({"isActive": False}, {}, True),
    ({}, {"closedItem": True}, False),                                       # сайт сам себе противоречит — верим «активно»
    ({"isActive": None}, {"closedItem": {"reason": "sold"}}, True), ({"isActive": None}, {"closedItem": {}}, False)])
def test_closed_is_what_the_site_says(own, extra, closed):
    page = routed(buyer(own=own, **extra)).replace("<div id='app'>", "<div id='app'>Похожее: объявление снято с публикации")
    assert parse_item_page(page, f"https://www.avito.ru/x/iphone_{N + 1}").closed is closed


def test_page_data_is_not_trusted_blindly():
    odd = buyer(own={"price": "45", "formattedPrice": {"isHasValue": False, "value": 0}, "description": None, "geo": None, "address": 5},
                paramsBlock={"items": "нет"}, viewStat=None, seller=[], rating={"scoreFloat": "x"}, publicProfile=1)
    f = state.item([{"a": odd}])
    assert f["price"] is None and f["params"] == {} and f["views"] is None and f["seller"] == "" and f["seller_rating"] == ""
    assert state.item([]) is None and state.item([{"item": {"title": "x"}}, None, 5]) is None


@pytest.mark.parametrize(("text", "want"), [
    ("На Авито с марта 2015", "марта 2015"), ("с мая 2020", "мая 2020"), ("Май 2020", "мая 2020"), ("2019-11-02T10:00", "ноября 2019"),
    ("02.12.2018", "декабря 2018"), ("на сайте с 2012 года", "2012 года"), ("недавно", ""), ("", ""), ("2019-77", "2019 года")])
def test_since(text, want):
    assert state.since(text) == want


# ------------------------------------------------------------------ выдача: другие виды страницы

def test_other_kinds_of_cards():
    snippet = ('<div class="x"><div><a data-marker="snippetTitle" href="/moskva/telefony/iphone_{0}">iPhone {0}</a></div>'
               '<p data-marker="snippetPrice"><span data-marker="snippetPriceValue">45 000 ₽</span></p>'
               '<span data-marker="snippetLocation">Сокол</span></div>')
    got = parse_search("<div>" + "".join(snippet.format(N + i) for i in range(4)) + "</div>")
    assert [(l.item_id, l.price, l.address) for l in got] == [(str(N + i), 45000, "Сокол") for i in range(4)]
    by_id = "".join(f'<div data-item-id="{N + i}"><a itemprop="url" href="/moskva/telefony/iphone_{N + i}">iPhone</a></div>'
                    for i in range(3))
    assert [l.item_id for l in parse_search(by_id)] == [str(N + i) for i in range(3)]


def test_reserved_and_no_price_in_search():
    data = [offer(0), offer(1, isReserved=True), offer(2, isReserved=False), offer(3, priceDetailed={"value": 1, "hasValue": False})]
    got = parse_search(state_script(data))
    assert [l.reserved for l in got] == [None, True, False, None] and got[3].price is None
    # карточки читаются из вёрстки, а о брони говорят только данные
    page = search_page([card(str(N + i), f"iPhone {i}", 45000 + i) for i in range(4)]).replace("</body>", state_script(data) + "</body>")
    got = parse_search(page)
    assert [l.reserved for l in got] == [None, True, False, None] and [l.price for l in got] == [45000, 45001, 45002, 45003]


# ------------------------------------------------------------------ блокировки

@pytest.mark.parametrize("status", [401, 403, 429, 439])
def test_refusals_are_blocks(status):
    assert detect_block("<html></html>", status) == f"HTTP {status}"


@pytest.mark.parametrize("html", ['<div class="firewall-container"></div>', '{"error":"too-many-requests"}',
                                  "<h1>Проверка безопасности</h1>"])
def test_check_pages_are_blocks(html):
    assert detect_block(html, 200)


async def test_removed_and_odd_answers():
    f, _ = make(mode="http", http=FetchResult("", 410, "http"))
    with pytest.raises(LookupError):
        await f.get("u")
    f, calls = make(mode="http", http=FetchResult("<html>bad</html>", 400, "http"))
    with pytest.raises(ConnectionError):
        await f.get("u")
    assert len(calls) == 2


async def test_browser_that_passed_the_check_is_trusted():
    """Код 439 остался от проверки, а страница после неё уже настоящая."""
    f, _ = make(http=FetchResult("", 439, "http"), browser=FetchResult(OK, 439, "browser"))
    assert await f.get("u") == OK


async def test_no_knocking_while_the_site_asks_to_wait():
    f, calls = make(mode="http", http=FetchResult(BLOCK_PAGE, 403, "http"))
    with pytest.raises(BlockedError):
        await f.get("u", patient=True)
    assert len(calls) == 1                                                   # второй раз с того же адреса — бессмысленно
    for url in ("u", "u2"):
        with pytest.raises(RestingError) as e:
            await f.get(url, patient=True)
        assert 290 < e.value.seconds <= 300 and "5 мин" in str(e.value)
    assert len(calls) == 1
    await_ = f.get("https://auto.drom.ru/", patient=True)                    # Дром тут ни при чём
    with pytest.raises(BlockedError):
        await await_
    assert len(calls) == 2
    f.http.fetch = make(http=FetchResult(OK, 200, "http"))[0].http.fetch
    assert await f.get("u") == OK and await f.get("u3", patient=True) == OK  # человек попробовал сам — открылось, пауза снята


async def test_browser_mode_does_not_knock_twice():
    f, calls = make(mode="browser", browser=FetchResult(BLOCK_PAGE, 403, "browser"))
    with pytest.raises(BlockedError):
        await f.get("u")
    assert len(calls) == 1


async def test_another_address_is_still_tried():
    f, calls = make(mode="http", proxies=["http://a:1", "http://b:2"],
                    http=lambda p: FetchResult(OK, 200, "http") if "b" in p else FetchResult(BLOCK_PAGE, 403, "http"))
    assert await f.get("u", patient=True) == OK and [c[1] for c in calls] == ["http://a:1", "http://b:2"]
    assert await f.get("u2", patient=True) == OK                             # один остывает, второй работает


def test_pause_grows_but_not_forever():
    for proxies, top in ((["http://a:1", "http://b:2"], 7200), ([], 1800)):
        pool = ProxyPool.from_list(proxies)
        for _ in range(40):
            pool.report_block(pool.states[0], "403")
        assert top - 5 < pool.states[0].cooldown_until - time.monotonic() <= top
    pool = ProxyPool.from_list([])
    for _ in range(5):
        pool.report_error(pool.states[0], "нет сети")
    assert pool.rest == 0                                                    # обрыв связи — не блокировка: пробуем дальше


async def test_schedule_waits_out_the_pause(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    fetcher.error = RestingError(1500)
    before = await repo.get_search(sid)
    res = await check()
    s = await repo.get_search(sid)
    assert fetcher.patient[-1] is True
    await m.check(s, manual=True)
    assert fetcher.patient[-1] is False                                      # человек нажал сам — пробуем сразу
    assert not res.ok and "Авито ограничил доступ" in s.last_error and s.error_streak == 0 and s.checks == before.checks
    assert 1500 <= (s.next_check_at - repo.utcnow()).total_seconds() + 5 <= 1570


async def test_long_block_is_told_once_per_site(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    second = await repo.create_search(1, "ещё", URL + "&d=1", 300)
    fake_session.clear()
    fetcher.error = BlockedError("HTTP 429")
    for _ in range(6):
        await check()
    assert not fake_session.texts()                                          # короткая блокировка — дело обычное
    m._shut["avito"] = (datetime.now() - timedelta(hours=30), datetime.now() - timedelta(hours=9))
    await check()
    assert not fake_session.texts()                                          # всё это время никто не пробовал — отсчёт заново
    m._shut["avito"] = (datetime.now() - timedelta(hours=3), datetime.now())
    for _ in range(3):
        await check()
        await m.check(await repo.get_search(second.id))
    assert len(fake_session.texts()) == 1 and "Авито не пускает" in fake_session.texts()[0]
    fetcher.error = None
    await check([])
    await check([])
    assert len(fake_session.texts()) == 2 and "Авито снова открывается" in fake_session.texts()[1]


async def test_night_checks_are_rarer(db, bot, fetcher, cfg, monkeypatch):
    m, sid, _ = await start(cfg, bot, fetcher)
    await repo.update_user(1, quiet_from=23, quiet_to=8)
    s, user = await repo.get_search(sid), await repo.get_user(1)

    def pace(hour, minute=0, interval=300):
        monkeypatch.setattr(m, "now_local", lambda: datetime(2026, 5, 5, hour, minute))
        s.interval = interval
        return m._pace(s, user)
    assert 255 <= pace(12) <= 360 and 765 <= pace(2) <= 1080
    assert pace(3, interval=1800) == 3600 and pace(7, 50) <= 660             # не реже раза в час; к утру — вовремя
    assert pace(3, interval=7200) >= 6000                                    # редкое отслеживание чаще не станет
    await repo.update_user(1, quiet_from=None, quiet_to=None)
    user = await repo.get_user(1)
    assert pace(3) <= 360


# ------------------------------------------------------------------ бронь

def page_of(*offers) -> str:
    return f"<html><body>{state_script(list(offers))}</body></html>"


async def test_reserved_waits_until_it_is_free(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    fake_session.clear()
    old = [offer(i, isReserved=False) for i in range(10, 13)]
    fetcher.pages[URL] = page_of(offer(1, isReserved=True), *old[:1])
    await check()
    assert len(fake_session.sent("SendPhoto")) == 1                          # пришло только свободное
    item = (await repo.skipped_items(sid))[0]
    assert item.skip_reason == repo.RESERVED and not item.notified
    fake_session.clear()
    fetcher.pages[URL] = page_of(offer(1), *old[:1])                         # страница о брони молчит — не выдумываем
    await check()
    assert not fake_session.sent()
    fetcher.pages[URL] = page_of(offer(1, isReserved=False), *old[:1])
    res = await check()
    caption = fake_session.sent("SendPhoto")[0]["caption"]
    assert res.sent == 1 and "🔓" in caption and "Бронь сняли" in caption
    await check()
    assert len(fake_session.sent("SendPhoto")) == 1                          # второй раз не присылаем


async def test_freed_and_cheaper_is_one_message(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    fetcher.pages[URL] = page_of(offer(1, isReserved=True))
    await check()
    fake_session.clear()
    fetcher.pages[URL] = page_of(offer(1, isReserved=False, priceDetailed={"value": 38000, "hasValue": True}))
    await check()
    await check()
    sent = fake_session.sent("SendPhoto")
    assert len(sent) == 1 and "Бронь сняли" in sent[0]["caption"] and "38 000 ₽" in sent[0]["caption"]


async def test_drop_during_reservation_is_told_when_free(db, bot, fake_session, fetcher, cfg):
    """Прислали, потом забронировали и снизили цену: про чужую покупку молчим, а сорвётся — скажем."""
    m, sid, check = await start(cfg, bot, fetcher)

    async def look(busy, price):
        fetcher.pages[URL] = page_of(offer(1, isReserved=busy, priceDetailed={"value": price, "hasValue": True}))
        fake_session.clear()
        await check()
        return [d["caption"] for d in fake_session.sent("SendPhoto")]
    assert "🆕" in (await look(False, 50000))[0]
    assert await look(True, 50000) == [] and await look(True, 42000) == []
    got = await look(False, 42000)
    assert len(got) == 1 and "📉" in got[0] and "50 000" in got[0] and "42 000" in got[0]
    assert await look(False, 42000) == [] and await look(True, 42000) == [] and await look(False, 42000) == []


async def test_freed_at_night_waits_for_morning(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher, first=[])
    await repo.update_user(1, quiet_from=23, quiet_to=8)
    monkeypatch.setattr(m, "now_local", lambda: datetime(2026, 5, 5, 3, 0))
    fetcher.pages[URL] = page_of(offer(1, isReserved=True))
    await check()
    fetcher.pages[URL] = page_of(offer(1, isReserved=False))
    fake_session.clear()
    await check()
    assert not fake_session.sent()
    monkeypatch.setattr(m, "now_local", lambda: datetime(2026, 5, 5, 9, 0))
    await m.flush_pending()
    assert "Бронь сняли" in fake_session.sent("SendPhoto")[0]["caption"]


async def test_freed_but_filtered_stays_silent(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    fetcher.pages[URL] = page_of(offer(1, isReserved=True))
    await check()
    await repo.update_search(sid, max_price=20000)
    fake_session.clear()
    fetcher.pages[URL] = page_of(offer(1, isReserved=False))
    await check()
    assert not fake_session.sent() and (await repo.skipped_items(sid))[0].skip_reason != repo.RESERVED


async def test_favorite_reservation_is_told(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    url = f"https://www.avito.ru/moskva/telefony/iphone_{N + 1}"
    await repo.add_favorite(1, str(N + 1), "iPhone 13", url, 45000)
    fake_session.clear()

    async def look(**own):
        fetcher.pages[url] = routed(buyer(own=own))
        fav = (await repo.list_favorites(1))[0]
        await repo.update_favorite(fav.id, checked_at=None)
        await m.check_favorite()
        return fake_session.texts()
    assert await look() == [] and await look(isReserved=False) == []
    assert "Забронировано" in (await look(isReserved=True))[0]
    assert len(await look(isReserved=True)) == 1 and len(await look()) == 1
    assert "Бронь сняли" in (await look(isReserved=False))[1]


# ------------------------------------------------------------------ перечитать объявление

async def one_item(cfg, bot, fetcher, **kw):
    m, sid, check = await start(cfg, bot, fetcher)
    url = f"{ITEM}21"
    fetcher.pages[url] = ITEM_PAGE
    await check([card("21", "iPhone 13 128", 45000, **kw)])
    return m, url, (await repo.recent_items(sid))[0]


async def test_old_page_is_read_again(db, bot, fetcher, cfg):
    m, url, item = await one_item(cfg, bot, fetcher)
    assert item.is_full and item.full_at and not repo.is_stale(item)
    before = len(fetcher.requests)
    assert (await A.ensure_full(item, m, refresh=True))[1] == "" and len(fetcher.requests) == before      # только что читали
    await repo.update_item(item.id, full_at=repo.utcnow() - timedelta(hours=7))
    item = (await repo.get_item(item.id))[0]
    assert repo.is_stale(item)
    assert (await A.ensure_full(item, m))[1] == "" and len(fetcher.requests) == before          # вопросам хватает и этого
    fetcher.pages[url] = ITEM_PAGE.replace("45000", "41000").replace("45 000", "41 000")
    item, warn = await A.ensure_full(item, m, refresh=True)
    assert item.price == 41000 and not warn and not repo.is_stale(item)
    assert [p for _, p in await repo.price_history(item.item_id, item.first_seen, item.first_price, item.price)] == [45000, 41000]


@pytest.mark.parametrize(("trouble", "words", "gone"), [
    ("404", "снято с публикации", True), ("closed", "снято с публикации", True),
    ("block", "ограничил доступ — показываю, что видел", False),
    ("net", "Не удалось открыть объявление — показываю, что видел", False), ("blank", "", False)])
async def test_reading_again_never_loses_what_is_known(db, bot, fetcher, cfg, trouble, words, gone):
    m, url, item = await one_item(cfg, bot, fetcher)
    await repo.update_item(item.id, full_at=repo.utcnow() - timedelta(days=1))
    item = (await repo.get_item(item.id))[0]
    if trouble == "closed":
        fetcher.pages[url] = "<b>Объявление снято с публикации</b>" + ITEM_PAGE.replace("пользовался аккуратно", "")
    elif trouble == "blank":
        fetcher.pages[url] = "<html><h1>iPhone 13</h1></html>"
    else:
        fetcher.error = {"404": LookupError("404"), "block": BlockedError("HTTP 429"), "net": ConnectionError("нет сети")}[trouble]
    fresh, warn = await A.ensure_full(item, m, refresh=True)
    assert words in warn and bool(words) == bool(warn)
    assert "пользовался аккуратно" in fresh.description and fresh.params and (fresh.skip_reason == repo.GONE) is gone


async def test_old_views_of_today_are_forgotten(db, bot, fetcher, cfg):
    m, url, item = await one_item(cfg, bot, fetcher)
    full = parse_item_page(routed(buyer(21)), f"https://www.avito.ru/x/iphone_{N + 21}")
    await repo.save_full_item(item.id, full)
    got = repo.item_to_listing((await repo.get_item(item.id))[0])
    assert (got.views, got.views_today, got.seller_since, got.seller_reply) == (1240, 32, "марта 2015", "Отвечает около часа")
    await repo.update_item(item.id, full_at=repo.utcnow() - timedelta(days=1))
    got = repo.item_to_listing((await repo.get_item(item.id))[0])
    assert got.views == 1240 and got.views_today is None
    await repo.update_item(item.id, extra="не json")
    assert repo.item_to_listing((await repo.get_item(item.id))[0]).views is None


# ------------------------------------------------------------------ что из этого видит человек

def lot(**kw) -> Listing:
    return Listing("1", "iPhone 13 128 ГБ", "https://www.avito.ru/x/iphone_1", kw.pop("price", 45000), **kw)


def test_profile_age():
    today = date(2026, 5, 20)
    assert profile_months("марта 2015", today) == 134 and profile_months("2024 года", today) == 23 and profile_months("", today) is None
    assert new_profile(lot(seller_since="апреля 2026"), today)
    assert not new_profile(lot(seller_since="апреля 2026", seller_rating="5,0"), today)
    assert not new_profile(lot(seller_since="2026 года"), today) and not new_profile(lot(seller_since="января 2026"), today)


def test_words_about_seller_and_views():
    l = lot(views=1242, views_today=12, seller_since="марта 2015", seller_reply="Отвечает около часа")
    assert views_text(l) == "смотрели 1 242 раза, сегодня 12" and seller_facts(l) == ["на Авито с марта 2015", "отвечает около часа"]
    assert views_text(lot()) == "" and seller_facts(lot()) == [] and views_text(lot(views=0)) == "смотрели 0 раз"
    assert views_text(lot(views=64, views_today=64)) == "смотрели 64 раза"
    assert seller_facts(lot(site="drom", seller_since="2019 года")) == ["на Дроме с 2019 года"]


def test_new_profile_with_low_price_is_flagged():
    month = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря")
    fresh = lot(price=20000, seller_since=f"{month[date.today().month - 1]} {date.today().year}")
    assert any("совсем новый" in t for t in analyze(fresh, "", 45000).flags)
    assert not analyze(lot(price=44000, seller_since=fresh.seller_since), "", 45000).flags
    assert not any("совсем новый" in t for t in analyze(lot(price=20000, seller_since="марта 2015"), "", 45000).flags)


def test_views_change_the_bargain():
    usual, rare, hot = bargain(lot()), bargain(lot(views=60, views_days=20)), bargain(lot(views=5000, views_today=240, views_days=20))
    assert rare.offer < usual.offer < hot.offer
    assert any("смотрят редко: 60 раз за 20 дней" in r for r in rare.reasons)
    assert any("240 раз — спрос большой" in r for r in hot.reasons)
    assert bargain(lot(views=5, views_days=0)).offer == usual.offer          # только выложили — просмотров и не должно быть


def test_drom_date_and_views():
    page = DROM_ITEM_PAGE.replace("<div>Собственник</div>", "<div>Собственник</div><div>Объявление 51234567 от 03.05.2026</div>"
                                  '<div data-ftid="bull-page_bull-views">1 204</div>')
    l = parse_drom(page, "https://moscow.drom.ru/toyota/camry/51234567.html")
    assert l.date_text == "03.05.2026" and l.views == 1204 and l.views_days is not None
    assert parse_age("03.05.2026", datetime(2026, 5, 10)) == timedelta(days=7)
    assert parse_age("99.99.2026") is None and parse_drom(DROM_ITEM_PAGE).date_text == ""


async def test_dossier_tells_what_page_data_was_found():
    c = doctor.SiteCheck("avito", "x", "https://www.avito.ru/x")
    c.pages = {"search": page_of(offer(1), offer(2)), "item": routed(buyer())}
    with zipfile.ZipFile(io.BytesIO(doctor.dossier([c], "отчёт", []))) as z:
        text = z.read("report.txt").decode()
    assert "объявлений 2" in text and "views" in text and "seller_since" in text
