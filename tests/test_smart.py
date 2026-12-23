"""Умная часть монитора: полная проверка, надёжная доставка, снижение цены, избранное, сводка, обратная связь."""
import json
from datetime import timedelta

import pytest
from aiogram.exceptions import TelegramNetworkError

from avitobot.avito.parser import BlockedError
from avitobot.db import repo
from avitobot.monitor import service
from avitobot.monitor.service import Monitor

from .fixtures import DROM_ITEM_PAGE, ITEM_PAGE, card, drom_card, drom_page, search_page
from .test_bot import buttons, cb_update, msg_update
from .test_wizard import env, press, wizard_screen  # noqa: F401  (фикстура)

URL = "https://www.avito.ru/moskva/telefony?q=iphone+13&s=104"
DROM_URL = "https://auto.drom.ru/region77/toyota/camry/"
A = "https://www.avito.ru/moskva/telefony/iphone_"
D = "https://moscow.drom.ru/toyota/camry/"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    async def no_sleep(*_):
        return None
    monkeypatch.setattr(service.asyncio, "sleep", no_sleep)


async def start(cfg, bot, fetcher, url=URL, site="avito", first=None, **fields):
    await repo.get_or_create_user(1, "u", "User", True)
    s = await repo.create_search(1, "поиск", url, 300, site=site, **fields)
    m = Monitor(bot, fetcher, cfg)
    page = search_page if site == "avito" else drom_page
    fetcher.pages[url] = page(first or [])

    async def check(cards=None):
        if cards is not None:
            fetcher.pages[url] = page(cards)
        return await m.check(await repo.get_search(s.id))
    await check()
    return m, s.id, check


def item_page(desc: str = "Продаю телефон, пользовался аккуратно.", seller: str = "") -> str:
    page = ITEM_PAGE.replace("Продаю телефон, пользовался аккуратно.", desc)
    return page.replace(">Иван</div>", f'><a href="/user/{seller}/profile">Иван</a></div>') if seller else page


async def test_deep_check_reads_full_text(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    fake_session.clear()
    fetcher.pages[A + "11"] = item_page("Экран разбит, не включается, продаю как есть.")      # в карточке этого нет
    fetcher.pages[A + "12"] = item_page("Продаю свой, всё работает, отдам с чеком.")
    fetcher.pages[A + "13"] = item_page().replace("<h1 ", "<b>Объявление снято с публикации</b><h1 ", 1)
    res = await check([card("11", "iPhone 13 128", 40000), card("12", "iPhone 13 128 синий", 41000),
                       card("13", "iPhone 13 128 белый", 42000)])
    assert res.deep == 3 and res.sent == 1
    assert res.skipped == {"🧹 неисправное / на запчасти": 1, repo.GONE: 1}
    caption = fake_session.sent("SendPhoto")[0]["caption"]
    assert "синий" in caption and "проверено целиком" in caption and "/100" in caption


async def test_deep_check_survives_blocking(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    real = fetcher.get

    async def get(url, use_cache=True, patient=False):
        if url.startswith(A):
            fetcher.requests.append(url)
            raise BlockedError("Доступ ограничен")
        return await real(url, use_cache)
    monkeypatch.setattr(fetcher, "get", get)
    res = await check([card(str(i), f"iPhone 13 128 №{i}", 40000 + i) for i in range(21, 24)])
    assert res.sent == 3 and res.deep == 1 and m.deep_paused("avito") and not m.deep_paused("drom")
    # следующая проверка объявления не открывает, но карточки приходят
    before = len(fetcher.requests)
    res = await check([card("24", "iPhone 13 128 новый", 39000)])
    assert res.sent == 1 and len(fetcher.requests) == before + 1         # только сама выдача


async def test_drom_words_are_searched_in_full_text(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher, DROM_URL, "drom", include_words="один владелец")
    fetcher.pages[D + "50000001.html"] = DROM_ITEM_PAGE
    fetcher.pages[D + "50000002.html"] = DROM_ITEM_PAGE.replace("Один владелец, ", "")
    specs = ["2.5 л", "бензин", "АКПП", "90 тыс. км"]
    res = await check([drom_card("50000001", "Toyota Camry, 2019", 2_450_000, specs),
                       drom_card("50000002", "Toyota Camry, 2018", 2_300_000, specs)])
    assert res.sent == 1 and res.skipped == {"нет нужных слов": 1}


async def test_network_failure_does_not_lose_ads(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    fake_session.clear()
    real = fake_session.make_request

    async def down(bot_, method, timeout=None):
        raise TelegramNetworkError(method=method, message="нет сети")
    monkeypatch.setattr(fake_session, "make_request", down)
    res = await check([card("31", "iPhone 13 128", 40000), card("32", "iPhone 13 128 синий", 41000)])
    assert res.sent == 0
    await m.flush_pending()                       # сети всё ещё нет — очередь сохраняется
    monkeypatch.setattr(fake_session, "make_request", real)
    await m.flush_pending()
    assert len(fake_session.sent()) == 2
    await m.flush_pending()
    assert len(fake_session.sent()) == 2          # и второй раз не приходит


async def test_many_new_ads_open_next_pages(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 40000)])
    fetcher.pages[URL + "&p=2"] = search_page([card(str(200 + i), f"iPhone 13 128 цвет {i}", 41000 + i) for i in range(5)]
                                              + [card("1", "iPhone 13 128", 40000)])
    res = await check([card(str(100 + i), f"iPhone 13 128 вариант {i}", 40100 + i) for i in range(25)])
    assert res.new == 30 and res.sent == service.MAX_CARDS_PER_CHECK
    assert any("Ещё 20 новых" in t for t in fake_session.texts())


async def test_small_drops_add_up(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 50000)])
    fake_session.clear()
    drops = []
    for price in (49500, 49000, 48500, 48000, 47500, 47000):      # каждое −1%, вместе заметно
        res = await check([card("1", "iPhone 13 128", price)])
        drops.append(res.price_drops)
    assert sum(drops) >= 1 and drops[0] == 0
    first = fake_session.sent("SendPhoto")[0]["caption"]
    assert "<s>50 000 ₽</s>" in first


async def test_price_enters_the_range(db, bot, fake_session, fetcher, cfg):
    """Было дороже лимита, подешевело чуть-чуть и вошло в диапазон — порог «снижение от N%» тут ни при чём."""
    m, sid, check = await start(cfg, bot, fetcher, max_price=50000)
    res = await check([card("1", "iPhone 13 128", 50500)])
    assert res.sent == 0 and res.skipped == {"цена выше диапазона": 1}
    fake_session.clear()
    res = await check([card("1", "iPhone 13 128", 49900)])
    assert res.price_drops == 1 and "49 900 ₽" in fake_session.sent("SendPhoto")[0]["caption"]
    res = await check([card("1", "iPhone 13 128", 49800)])
    assert res.price_drops == 0


async def test_edit_during_check_sends_nothing(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    real = fetcher.get

    async def get(url, use_cache=True, patient=False):
        await repo.update_search(sid, url="https://www.avito.ru/all?q=ps5&s=104", initialized=False)
        return await real(url, use_cache)
    monkeypatch.setattr(fetcher, "get", get)
    fake_session.clear()
    res = await check([card("41", "iPhone 13 128", 40000)])
    assert not res.ok and not fake_session.sent()
    assert not (await repo.get_search(sid)).initialized


async def test_junk_does_not_spoil_prices(db, bot, fake_session, fetcher, cfg):
    cards = [card(str(i), "iPhone 13 128", 45000 + i * 100, address=f"Москва, {i}") for i in range(10)]
    cards += [card(str(50 + i), "Чехол для iPhone 13", 500) for i in range(8)]
    m, sid, check = await start(cfg, bot, fetcher, first=cards)
    prices = [s.price for s in await repo.market_samples(sid)]
    assert len(prices) == 10 and min(prices) == 45000
    assert (await repo.get_search(sid)).junk_total == 8
    user = await repo.get_user(1)
    best = await m.best_items(await repo.get_search(sid), user)
    assert len(best) == 5 and all("Чехол" not in it.title for it, _, _ in best)
    assert best[0][2].score.value >= best[-1][2].score.value
    total, passed, reasons = await m.preview(await repo.get_search(sid), user)
    assert (total, passed) == (18, 10) and sum(reasons.values()) == 8


async def test_old_date_text_keeps_counting(db, bot, fetcher, cfg):
    """«5 минут назад» через три часа — это «3 ч. назад», иначе «🏆 Лучшее» считало бы старьё свежим."""
    from sqlalchemy import update

    from avitobot.db.models import Item
    from avitobot.db.session import session
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 50000, date="5 минут назад")])
    item = (await repo.search_items(sid, 1))[0]
    assert repo.item_to_listing(item).date_text == "5 минут назад"
    async with session() as s:
        await s.execute(update(Item).values(first_seen=repo.utcnow() - timedelta(hours=3)))
        await s.commit()
    item = (await repo.search_items(sid, 1))[0]
    assert repo.item_to_listing(item).date_text == "3 ч. назад"


async def test_min_score_filter(db, bot, fake_session, fetcher, cfg):
    first = [card(str(i), "iPhone 13 128", 45000 + i * 100, address=f"Москва, {i}") for i in range(10)]
    m, sid, check = await start(cfg, bot, fetcher, first=first, min_score=65)
    res = await check([card("61", "iPhone 13 128 чёрный", 36000), card("62", "iPhone 13 128 белый", 52000)])
    assert res.sent == 1 and res.skipped == {"оценка ниже 65": 1}


async def test_favorites_watch(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("4012345678", "iPhone 13 128", 50000)])
    url = A + "4012345678"
    await repo.add_favorite(1, "4012345678", "iPhone 13 128", url, 50000)
    assert not await m.check_favorite()                                  # только что добавили — рано
    fav = (await repo.list_favorites(1))[0]
    old = repo.utcnow() - timedelta(hours=7)
    await repo.update_favorite(fav.id, checked_at=old)
    fetcher.pages[url] = item_page()                                     # на странице 45 000
    fake_session.clear()
    assert await m.check_favorite()
    assert "Избранное подешевело" in fake_session.texts()[0] and "<b>45 000 ₽</b>" in fake_session.texts()[0]
    assert (await repo.list_favorites(1))[0].price == 45000
    await repo.update_favorite(fav.id, checked_at=old)
    fetcher.pages[url] = item_page().replace("<h1 ", "<b>Объявление снято с публикации</b><h1 ", 1)
    await m.check_favorite()
    assert "Снято с публикации" in fake_session.texts()[-1] and (await repo.list_favorites(1))[0].gone
    assert not await m.check_favorite()                                  # снятое больше не проверяем


async def test_daily_digest_once_a_day(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    await check([card("71", "iPhone 13 128", 40000), card("72", "Чехол для iPhone 13", 500)])
    await repo.update_user(1, digest_hour=m.now_local().hour)
    fake_session.clear()
    await m.send_digests()
    await m.send_digests()
    assert len(fake_session.texts()) == 1
    text = fake_session.texts()[0]
    assert "Сводка за сутки" in text and "новых 1, отсеяно 1" in text and "Лучшее за день" in text


async def test_feedback_tunes_filters(env):  # noqa: F811
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/start"))
    search = await repo.create_search(1, "айфоны", URL, 300)
    fetcher.pages[URL] = search_page([])
    await monitor.check_now(search.id)
    fetcher.pages[URL] = search_page([card("81", "iPhone 13 128 красный", 40000, seller_id="seller0001"),
                                      card("82", "iPhone 13 128 синий", 41000), card("83", "Чехол iPhone 13", 500)])
    s.clear()
    await monitor.check_now(search.id)
    items = {i.item_id: i for i in await repo.search_items(search.id, 10)}
    assert "👎 Не то" in [b["text"] for b in buttons(s.sent("SendPhoto")[0])]

    await send(cb_update(f"fb:seller:{items['81'].id}:0"))
    assert [x.seller_id for x in await repo.blocked_sellers(1)] == ["u:seller0001"]
    await send(cb_update(f"fb:word:{items['82'].id}:2"))                 # iphone, 13, 128, синий → «128»
    await send(cb_update(f"fb:price:{items['82'].id}:0"))
    tuned = await repo.get_search(search.id)
    assert tuned.max_price == 40999 and '"128"' in tuned.exclude_words and tuned.initialized

    # отсеянное можно вернуть — и сразу выключить ошибившееся правило
    s.clear()
    await send(cb_update(f"se:skipped:{search.id}:0"))
    assert "Чехол" in s.texts()[-1] and f"fb:restore:{items['83'].id}:0" in [b["callback_data"] for b in buttons(s.sent()[-1])]
    await send(cb_update(f"fb:restore:{items['83'].id}:0"))
    off = next(b["callback_data"] for b in buttons(s.sent()[-1]) if "Выключить правило" in b["text"])
    await send(cb_update(off))
    from avitobot import prefs as P
    assert "accessory" not in P.own_rules(await repo.get_search(search.id))
    await send(cb_update("sl:list:0"))
    await send(cb_update(f"sl:del:{(await repo.blocked_sellers(1))[0].id}"))
    assert not await repo.blocked_sellers(1)


async def test_wizard_save_keeps_words_and_score(env):  # noqa: F811
    """«🧩 Параметры → Сохранить» раньше стирало свои стоп-слова."""
    send, s, fetcher, monitor, rt = env
    await send(msg_update("iphone 13 до 50к москва"))                    # одной фразой — сразу экран проверки
    assert "Всё готово" in wizard_screen(s)["text"] and "50 000" in wizard_screen(s)["text"]
    fetcher.pages["https://www.avito.ru/moskva/telefony?q=iphone+13&pmax=50000&s=104"] = search_page([])
    await send(cb_update("wz:save:"))
    sid = (await repo.list_searches(1))[0].id
    await repo.update_search(sid, exclude_words="витрина, скол", include_words="256", min_score=65)
    await send(cb_update(f"se:params:{sid}:0"))
    assert "Стоп-слова: витрина, скол" in wizard_screen(s)["text"]
    await send(cb_update("wz:save:"))
    after = await repo.get_search(sid)
    assert (after.exclude_words, after.include_words, after.min_score) == ("витрина, скол", "256", 65)
    # копия тоже переносит все фильтры
    await send(cb_update(f"se:dup:{sid}:0"))
    await send(cb_update("wz:save:"))
    twin = (await repo.list_searches(1))[-1]
    assert twin.id != sid and (twin.exclude_words, twin.include_words, twin.min_score) == ("витрина, скол", "256", 65)


async def test_quick_car_on_both_sites(env):  # noqa: F811
    send, s, fetcher, monitor, rt = env
    await send(msg_update("камри от 2018 до 2 млн новосиб"))
    text = wizard_screen(s)["text"]
    assert "Дром" in text and "Camry" in text and "от 2018 г." in text
    await send(cb_update(press(s, "Сразу на обеих")))
    fetcher.pages["https://auto.drom.ru/region54/toyota/camry/?maxprice=2000000&minyear=2018"] = drom_page([])
    fetcher.pages["https://www.avito.ru/novosibirsk/avtomobili?q=Toyota+Camry&pmax=2000000&s=104"] = search_page([])
    await send(cb_update("wz:save:"))
    drom, avito = await repo.list_searches(1)
    assert (drom.site, avito.site) == ("drom", "avito") and drom.initialized and avito.initialized
    assert json.loads(avito.car_filters) == {"year_min": 2018}


async def test_unknown_text_offers_search(env):  # noqa: F811
    send, s, fetcher, monitor, rt = env
    await send(msg_update("гитара фендер"))
    offer = buttons(s.sent()[-1])[0]
    assert "Отслеживать «гитара фендер»" in offer["text"]
    await send(cb_update(offer["callback_data"]))
    assert "гитара фендер" in wizard_screen(s)["text"] and "Всё готово" in wizard_screen(s)["text"]


async def test_filters_screen_shows_effect(env):  # noqa: F811
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/start"))
    search = await repo.create_search(1, "айфоны", URL, 300)
    fetcher.pages[URL] = search_page([card(str(i), "iPhone 13 128", 40000 + i * 1000, address=f"д. {i}") for i in range(10)])
    await monitor.check_now(search.id, quiet=True)
    await send(cb_update(f"se:filters:{search.id}:0"))
    assert "из 10 объявлений прошли бы <b>10</b>" in s.texts()[-1]
    await send(cb_update(f"se:price:{search.id}:0"))
    await send(msg_update("до 44000"))
    assert "прошли бы <b>5</b>" in s.texts()[-1] and "цена выше диапазона — 5" in s.texts()[-1]
    await send(cb_update(f"se:words_out:{search.id}:0"))
    await send(msg_update("+скол"))
    await send(cb_update(f"se:words_out:{search.id}:0"))
    await send(msg_update("+витрина"))
    assert (await repo.get_search(search.id)).exclude_words == "скол, витрина"


async def test_backup_is_a_working_database(db, tmp_path):
    import sqlite3

    from avitobot.db.session import backup
    await repo.get_or_create_user(1, "u", "User", True)
    path = tmp_path / "copy.sqlite3"
    await backup(path)
    with sqlite3.connect(path) as con:
        assert con.execute("select count(*) from users").fetchone() == (1,)
