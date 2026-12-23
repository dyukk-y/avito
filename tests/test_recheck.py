"""Случаи, найденные при повторной проверке: пустые страницы, пауза на полпути, обрыв связи, повторная оценка."""
import re
from datetime import timedelta
from html.parser import HTMLParser

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import User

from avitobot.analysis.text import analyze
from avitobot.avito.parser import BlockedError, Listing
from avitobot.bot import wizard_logic as W
from avitobot.bot.cards import MESSAGE_LIMIT, card_text, fit, full_text, visible_len
from avitobot.db import repo
from avitobot.monitor import service

from .fixtures import DROM_ITEM_PAGE, card, drom_card, search_page
from .test_bot import cb_update, msg_update
from .test_smart import DROM_URL, URL, A, D, fast, item_page, start  # noqa: F401  (фикстуры)
from .test_wizard import env, press  # noqa: F401  (фикстура)

SPECS = ["2.5 л", "бензин", "АКПП", "90 тыс. км"]
CARDS = [card(str(300 + i), f"iPhone 13 128 цвет {i}", 41_000 + i) for i in range(12)]


# --------------------------------------------------------------- пустая страница вместо выдачи

async def test_blank_page_is_not_a_reason_to_flood(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)                # первая страница пришла пустой
    assert "робот" in (await repo.get_search(sid)).last_error
    fake_session.clear()
    res = await check(CARDS)
    assert res.first_run and res.total == 12 and not fake_session.sent("SendPhoto")
    assert (await repo.get_search(sid)).last_error == ""
    res = await check([card("400", "iPhone 13 128 новый", 40_000), *CARDS])
    assert res.sent == 1


async def test_really_empty_search_reports_the_first_ad(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    fetcher.pages[URL] = "<html><body><h1>Ничего не найдено</h1></body></html>"
    await m.check(await repo.get_search(sid))
    assert (await repo.get_search(sid)).last_error == ""
    res = await check([card("401", "iPhone 13 128", 40_000)])
    assert res.sent == 1


# --------------------------------------------------------------- отслеживание изменили посреди проверки

async def test_pause_during_check_stops_sending(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    fake_session.clear()
    real = m.load_full

    async def load(url, patient=False):
        await repo.update_search(sid, is_active=False)             # нажали «⏸», пока бот читал первое объявление
        return await real(url)
    monkeypatch.setattr(m, "load_full", load)
    res = await check([card("1", "iPhone 13 128", 40_000), card("2", "iPhone 13 128 синий", 41_000)])
    assert res.sent == 0 and not fake_session.sent()
    monkeypatch.setattr(m, "load_full", real)
    await repo.update_search(sid, is_active=True)
    assert (await check()).sent == 2                               # запустили снова — ничего не потерялось


async def test_delete_during_check_is_harmless(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("9", "iPhone 13 128", 60_000)])
    fake_session.clear()

    async def load(url, patient=False):
        await repo.delete_search(sid)
        raise ConnectionError("нет сети")
    monkeypatch.setattr(m, "load_full", load)
    res = await check([card("1", "iPhone 13 128", 40_000), card("9", "iPhone 13 128", 50_000)])
    assert res.sent == 0 and not fake_session.sent()


async def test_error_of_the_old_link_does_not_stop_the_new_one(db, bot, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    await repo.update_search(sid, initialized=False)
    stale = await repo.get_search(sid)

    async def get(url, use_cache=True, patient=False):
        await repo.update_search(sid, url="https://www.avito.ru/all?q=ps5&s=104")
        raise LookupError("Страница не найдена (404)")
    monkeypatch.setattr(fetcher, "get", get)
    assert not (await m.check(stale)).ok
    now = await repo.get_search(sid)
    assert now.is_active and now.error_streak == 0 and now.last_error != "Страница не найдена (404)"


# --------------------------------------------------------------- Telegram недоступен

async def test_long_outage_does_not_retry_every_card(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    fake_session.clear()
    real, tries = fake_session.make_request, []

    async def down(bot_, method, timeout=None):
        tries.append(method)
        raise TelegramNetworkError(method=method, message="нет сети")
    monkeypatch.setattr(fake_session, "make_request", down)
    await check(CARDS[:5])
    assert len(tries) == 3 and m.tg_down                           # три попытки на первой карточке, остальные — сразу в очередь
    await m.flush_pending()
    assert len(tries) == 4 and len(await repo.list_pending(1)) == 5
    monkeypatch.setattr(fake_session, "make_request", real)
    await m.flush_pending()
    assert len(fake_session.sent()) == 5 and not await repo.list_pending(1) and not m.tg_down


async def test_digest_survives_a_failure(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    await repo.get_or_create_user(2, "u2", "Второй", True)
    await repo.create_search(2, "второй", URL, 300)
    for uid in (1, 2):
        await repo.update_user(uid, digest_hour=m.now_local().hour)
    fake_session.clear()
    real = m.digest_text

    async def broken(user):
        if user.id == 1:
            raise RuntimeError("сбой")
        return await real(user)
    monkeypatch.setattr(m, "digest_text", broken)
    await m.send_digests()
    assert [p["chat_id"] for p in fake_session.sent()] == [2]      # второй сводку получил
    monkeypatch.setattr(m, "digest_text", real)
    await m.send_digests()
    assert [p["chat_id"] for p in fake_session.sent()] == [2, 1]   # а первый — со второй попытки


# --------------------------------------------------------------- повторная оценка знакомых объявлений

async def test_price_drop_is_read_in_full_before_sending(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 50_000), card("2", "iPhone 13 128 синий", 50_000)])
    fetcher.pages[A + "1"] = item_page("Экран разбит, не включается.")
    fetcher.pages[A + "2"] = item_page("Всё работает, чек есть.")
    fake_session.clear()
    res = await check([card("1", "iPhone 13 128", 40_000), card("2", "iPhone 13 128 синий", 41_000)])
    assert res.price_drops == 1 and res.deep == 2
    caption = fake_session.sent("SendPhoto")[0]["caption"]
    assert "синий" in caption and "проверено целиком" in caption
    skipped = await repo.skipped_items(sid)
    assert [i.item_id for i in skipped] == ["1"] and "неисправное" in skipped[0].skip_reason


async def test_drom_price_drop_respects_needed_words(db, bot, fake_session, fetcher, cfg):
    first = [drom_card(f"5000000{i}", f"Toyota Camry, 201{i}", 2_000_000, SPECS) for i in (1, 2)]
    m, sid, check = await start(cfg, bot, fetcher, DROM_URL, "drom", first=first, include_words="один владелец")
    fetcher.pages[D + "50000001.html"] = DROM_ITEM_PAGE
    fetcher.pages[D + "50000002.html"] = DROM_ITEM_PAGE.replace("Один владелец, ", "")
    fake_session.clear()
    res = await check([drom_card(f"5000000{i}", f"Toyota Camry, 201{i}", 1_700_000, SPECS) for i in (1, 2)])
    assert res.price_drops == 1 and "2011" in fake_session.sent("SendPhoto")[0]["caption"]


async def test_best_follows_the_current_rules(db, bot, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 50_000), card("2", "Чехол для iPhone 13", 500)])
    user = await repo.get_user(1)
    assert [i.item_id for i, _, _ in await m.best_items(await repo.get_search(sid), user)] == ["1"]
    await repo.update_search(sid, junk='"off"')                    # выключили правила — старая пометка 🧹 больше не приговор
    assert {i.item_id for i, _, _ in await m.best_items(await repo.get_search(sid), user)} == {"1", "2"}
    assert (await m.preview(await repo.get_search(sid), user))[:2] == (2, 2)


# --------------------------------------------------------------- мастер и ввод

def test_fallback_keeps_words_of_the_user():
    d = {"site": "drom", "brand": "tesla", "model": "model_y", "model_name": "Model Y", "include": "автопилот, один владелец"}
    f = W.add_fallback(d)
    assert f["model"] == "" and f["include"] == "model y + автопилот, model y + один владелец"
    W.drop_fallback(f)
    assert f["include"] == "автопилот, один владелец" and "fallback_model" not in f
    f = W.add_fallback({**d, "include": ""})
    assert f["include"] == "model y"
    W.drop_fallback(f)
    assert f["include"] == ""


async def test_auto_name_follows_the_price(env):  # noqa: F811
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/start"))
    spec = {"site": "avito", "query": "велосипед", "pmax": 15_000, "city": "kazan", "cat": ""}
    for name, expected in ((W.default_name(spec), "велосипед · до 20 тыс · Казань"), ("Мой велик", "Мой велик")):
        x = await repo.create_search(1, name, W.build_url(spec), 300, spec=W.to_json(spec), max_price=15_000, initialized=True)
        fetcher.pages[W.build_url({**spec, "pmax": 20_000})] = search_page([])
        await send(cb_update(f"se:price:{x.id}:0"))
        await send(msg_update("до 20 тысяч"))
        x = await repo.get_search(x.id)
        assert (x.name, x.max_price) == (expected, 20_000) and "pmax=20000" in x.url


async def test_car_price_is_understood_in_filters(env):  # noqa: F811
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/start"))
    x = await repo.create_search(1, "Камри", DROM_URL, 300, site="drom", initialized=True)
    for text, expected in (("до 2.5", 2_500_000), ("900", 900_000), ("1 200 000", 1_200_000)):
        await send(cb_update(f"se:price:{x.id}:0"))
        await send(msg_update(text))
        assert (await repo.get_search(x.id)).max_price == expected


async def test_commands_interrupt_any_input(env):  # noqa: F811
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/start"))
    friend = User(id=8, is_bot=False, first_name="Друг")
    await repo.get_or_create_user(8, None, "Друг", True)
    await send(cb_update("adm:bc:"))
    s.clear()
    await send(msg_update("/cancel"))                              # раньше «/cancel» уходил рассылкой всем
    assert [p["chat_id"] for p in s.sent()] == [1] and "Отменено" in s.texts()[0]
    await send(msg_update("/settings", user=friend))
    await send(cb_update("st:sign:0", user=friend))
    s.clear()
    await send(msg_update("/favorites", user=friend))
    assert "Избранное" in s.texts()[0] and (await repo.get_user(8)).signature == ""
    await send(msg_update("/чтоэто"))
    assert "Не знаю такой команды" in s.texts()[-1]


# --------------------------------------------------------------- длинные сообщения

class _Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.open: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open.pop() == tag


def valid(html: str) -> bool:
    p = _Tags()
    p.feed(html)
    p.close()
    return not p.open and not re.search(r"<[^>]*$", html)


def test_long_texts_stay_valid_html():
    l = Listing("1", "iPhone 13 & <Pro> " * 10, "https://www.avito.ru/x_1", 45_000, is_full=True, image_url="https://i",
                description="Очень <длинное> описание & подробности 📱. " * 200, seller="Иван",
                params={f"Параметр {i}": "значение & <тег> " * 30 for i in range(20)})
    a = analyze(l)
    text = full_text(l, a)
    assert visible_len(text) <= MESSAGE_LIMIT and valid(text) and "Разбор" in text and "Совет" in text
    caption = card_text(l, a, search_name="поиск", max_len=1024)
    assert visible_len(caption) <= 1024 and valid(caption) and "45 000 ₽" in caption


def test_fit_drops_whole_lines():
    lines = [f'<a href="https://x">строка {i} 📉</a>' for i in range(1000)]
    text = fit(lines, more="…ещё")
    assert visible_len(text) <= MESSAGE_LIMIT and valid(text) and text.endswith("…ещё")
    assert fit(["а", "б"], more="…") == "а\nб"


async def test_night_summary_and_hidden_ads(db, bot, fake_session, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher, first=[card("1", "iPhone 13 128", 50_000), card("2", "iPhone 13 128 синий", 50_000)])
    for it in await repo.search_items(sid):
        await repo.add_pending(1, it.id, "new")
    await repo.hide_item(1, "1")                                   # скрыли, пока ждало утра
    fake_session.clear()
    await m.flush_pending()
    assert len(fake_session.sent()) == 1 and "синий" in fake_session.texts()[0]


async def test_favorite_news_is_repeated_after_outage(db, bot, fake_session, fetcher, cfg, monkeypatch):
    m, sid, check = await start(cfg, bot, fetcher)
    await repo.add_favorite(1, "4012345678", "iPhone 13", A + "4012345678", 50_000)
    fav = (await repo.list_favorites(1))[0]
    await repo.update_favorite(fav.id, checked_at=repo.utcnow() - timedelta(hours=7))
    real = m.bot.send_message

    async def down(*a, **kw):
        raise TelegramNetworkError(method=None, message="нет сети")
    monkeypatch.setattr(m.bot, "send_message", down)
    fetcher.pages[A + "4012345678"] = item_page().replace("<h1 ", "<b>Объявление снято с публикации</b><h1 ", 1)
    with pytest.raises(TelegramNetworkError):
        await m.check_favorite()
    assert not (await repo.list_favorites(1))[0].gone
    monkeypatch.setattr(m.bot, "send_message", real)
    await m.check_favorite()
    assert (await repo.list_favorites(1))[0].gone


async def test_blocked_site_is_explained(db, bot, fetcher, cfg):
    m, sid, check = await start(cfg, bot, fetcher)
    fetcher.error = BlockedError("Капча")
    assert "ограничил" in (await check()).error and service.EMPTY_PAGE not in (await repo.get_search(sid)).last_error
