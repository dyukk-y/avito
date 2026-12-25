"""Самопроверка, запасное чтение выдачи из данных страницы, наблюдение за вёрсткой, экономия памяти."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import time
import zipfile
from html import escape

import pytest

from avitobot import doctor, sites
from avitobot.app import tell_owner
from avitobot.avito import fetcher as F
from avitobot.avito import state
from avitobot.avito.parser import BlockedError, Listing, detect_block, parse_age, parse_search
from avitobot.db import repo
from avitobot.runtime import Runtime

from .fixtures import DROM_ITEM_PAGE, ITEM_PAGE, card, drom_card, drom_page, search_page
from .test_bot import buttons, cb_update, env, msg_update  # noqa: F401 — env нужен как фикстура

IMG = "https://00.img.avito.st/image/1/"
AV, DR = doctor.SAMPLES["avito"][1], doctor.SAMPLES["drom"][1]


# ------------------------------------------------------------------ выдача из данных страницы

def offer(n: int, **kw) -> dict:
    return {"id": 3_000_000_000 + n, "title": f"iPhone 13 128 ГБ №{n}", "urlPath": f"/moskva/telefony/iphone_{3_000_000_000 + n}?context=x",
            "description": "Состояние отличное", "priceDetailed": {"value": 45000 + n, "string": "45 000", "hasValue": True},
            "images": [{"208x156": f"{IMG}s{n}.jpg", "636x476": f"{IMG}b{n}.jpg"}], "geo": {"formattedAddress": "Москва, Сокол"},
            "sortTimeStamp": int((time.time() - 300) * 1000),
            "iva": {"UserInfoStep": [{"payload": {"profile": {"link": "/user/abcdef123456/profile?src=x", "title": "Иван"}}}]}} | kw


def state_script(items: list, extra: list | None = None) -> str:
    data = {"state": {"data": {"catalog": {"items": items, "extraBlockItems": extra or []}, "favorites": {"items": [offer(99)] * 60}}}}
    return f'<script type="mime/invalid" data-mfe-state="true">{escape(json.dumps(data, ensure_ascii=False))}</script>'


def test_search_survives_new_markup():
    """Карточек в вёрстке нет вовсе — читаем те же объявления из данных страницы."""
    page = f"<html><body><div class='new'></div>{state_script([offer(i) for i in range(6)], [offer(50)])}</body></html>"
    got = parse_search(page)
    assert [l.item_id for l in got] == [str(3_000_000_000 + i) for i in range(6)]          # без «других городов» и избранного
    l = got[2]
    assert (l.price, l.address, l.image_url, l.seller_id) == (45002, "Москва, Сокол", f"{IMG}b2.jpg", "u:abcdef123456")
    assert l.url == "https://www.avito.ru/moskva/telefony/iphone_3000000002" and l.date_text == "5 минут назад"
    assert parse_age(l.date_text).total_seconds() == 300 and detect_block(page + "captcha") is None


def test_lost_fields_come_from_page_data():
    """Карточки на месте, но цену из вёрстки убрали: добираем только то, чего не стало."""
    cards = [card(str(3_000_000_000 + i), f"Название {i}", None, "Своё описание") for i in range(6)]
    got = parse_search(search_page(cards).replace("</body>", state_script([offer(i) for i in range(5)]) + "</body>"))
    assert [l.price for l in got] == [45000, 45001, 45002, 45003, 45004, None]
    assert got[0].title == "Название 0" and got[0].description == "Своё описание"          # своё не затираем


@pytest.mark.parametrize("junk", ["{", "[]", "null", '{"catalog":{"items":[1,null,{"id":"x"}]}}', "[" * 5000,
                                  '{"items":[{"id":1,"title":5,"url":"/a"}]}'])
def test_broken_page_data_is_ignored(junk):
    assert parse_search(f'<script type="application/json">{junk}</script>') == []


def test_page_data_oddities():
    assert state.offer_price({"priceDetailed": {"value": 0}}) is None and state.offer_price({"price": True}) is None
    assert state.offer_price({"price": {"value": 1500.0}}) == 1500
    assert state.offer_place({"geo": {"geoReferences": [{"content": "Аэропорт"}]}}) == "Аэропорт"
    assert state.offer_place({"geo": None, "location": {"name": "Казань"}}) == "Казань" and state.offer_place({}) == ""
    now = 1_800_000_000
    assert [state.offer_date({"sortTimeStamp": now - s}, now) for s in (5, 60, 1260, 3600, 7200, 86400 * 5, -90000)] == [
        "только что", "1 минуту назад", "21 минуту назад", "1 час назад", "2 часа назад", "5 дней назад", ""]


def test_reading_page_data_is_fast():
    heavy = f"<script type='application/json'>{json.dumps({'x': [[{'a': ['данные'] * 20}] * 40] * 300})}</script>" + "<script>" * 3000
    start = time.perf_counter()
    assert parse_search(heavy) == []
    assert time.perf_counter() - start < 3


@pytest.mark.parametrize(("html", "empty"), [
    ("<p>Найдено 0 объявлений</p>", True), ("<p>1 230 объявлений</p>", False), ("<p>10 объявлений</p>", False),
    ("<h1>Ничего не найдено</h1>", True), ("<script>var t='ничего не найдено'</script><p>Подтвердите</p>", False)])
def test_empty_page_is_recognised_honestly(html, empty):
    assert sites.says_empty(html) is empty


# ------------------------------------------------------------------ наблюдение

def bare(n: int = 10, **kw) -> list[Listing]:
    fields = {"price": 1000, "image_url": "https://x/1.jpg", "address": "Москва"} | kw
    return [Listing(str(i), "Телефон", "https://www.avito.ru/x_1", **fields) for i in range(n)]


def test_watch_speaks_once_and_only_when_sure():
    w = doctor.Watch()
    assert [w.note("avito", bare(price=None), False) for _ in range(5)] == [""] * 5
    assert w.note("avito", bare(), False) == ""                                            # одна нормальная страница — отбой
    said = [w.note("avito", bare(price=None), False) for _ in range(20)]
    assert [x for x in said if x] == ["не читается: цена"]                                  # сказал один раз
    assert not any(w.note("drom", [], False) for _ in range(20))                            # пустая выдача — не поломка
    assert [x for x in (w.note("drom", [], True) for _ in range(20)) if x] == ["объявления не находятся"]
    assert not any(w.note("avito", bare(2, price=None), False) for _ in range(20))          # две карточки ни о чём не говорят


async def test_owner_hears_about_new_markup(db, bot, fake_session, fetcher, cfg):
    from avitobot.monitor.service import Monitor
    await repo.get_or_create_user(1, "u", "Хозяин", True)
    rt = Runtime(cfg)
    rt.owner_id = 1
    monitor = Monitor(bot, fetcher, cfg)
    monitor.on_trouble = lambda site, what: tell_owner(monitor, rt, site, what)
    url = "https://www.avito.ru/moskva/telefony?q=iphone&s=104"
    s = await repo.create_search(1, "iPhone", url, 300)
    fetcher.pages[url] = search_page([card(str(i), "iPhone 13", None) for i in range(100, 110)])
    for _ in range(7):
        await monitor.check(await repo.get_search(s.id), manual=True)
    await monitor.stop()
    told = [p for p in fake_session.sent("SendMessage") if "поменял страницу" in p["text"]]
    assert len(told) == 1 and "не читается: цена" in told[0]["text"]
    assert buttons(told[0])[0]["callback_data"] == "adm:doctor:"


# ------------------------------------------------------------------ самопроверка кнопкой

def healthy(fetcher) -> None:
    phones = [card(str(4_000_000_000 + i), "iPhone 13", 45000 + i, "Отличное состояние") for i in range(8)]
    fetcher.pages[AV] = search_page(phones)
    fetcher.pages["https://www.avito.ru/moskva/telefony/iphone_4000000000"] = ITEM_PAGE
    fetcher.pages[DR] = drom_page([drom_card(str(50_000_000 + i), "Toyota Camry, 2018", 1_500_000, ["2.5 л", "АКПП"]) for i in range(8)])
    for l in sites.parse_search("drom", fetcher.pages[DR]):
        fetcher.pages[l.url] = DROM_ITEM_PAGE


async def test_doctor_button(env):  # noqa: F811
    send, s, fetcher, monitor = env
    await send(msg_update("/start"))
    healthy(fetcher)
    s.clear()
    await send(cb_update("adm:doctor:"))
    text = s.sent("EditMessageText")[-1]
    assert "Самопроверка: всё в порядке" in text["text"] and text["text"].count("✅ всё читается") == 2
    assert "цена у всех" in text["text"] and "Приложение не включено" in text["text"]
    s.clear()
    await send(cb_update("adm:docfile:"))
    doc = s.sent("SendDocument")[0]
    names = zipfile.ZipFile(io.BytesIO(doc["document"].data)).namelist()
    assert set(names) == {"avito_search.html", "avito_item.html", "drom_search.html", "drom_item.html", "report.txt"}


async def test_doctor_uses_own_searches_and_is_for_admins_only(env):  # noqa: F811
    from .test_bot import User
    send, s, fetcher, monitor = env
    await send(msg_update("/start"))
    user = await repo.get_user(1)
    mine = await repo.create_search(1, "Мой поиск", "https://www.avito.ru/kazan?q=x", 300)
    assert await doctor.pick("avito", user) == ("Мой поиск", mine.url) and await doctor.pick("drom", user) == doctor.SAMPLES["drom"]
    stranger = User(id=7, is_bot=False, first_name="Чужой")
    await repo.get_or_create_user(7, "x", "Чужой", True)
    s.clear()
    await send(cb_update("adm:doctor:", stranger))
    assert not s.sent("SendMessage", "EditMessageText") and not fetcher.requests


class Broken:
    """Загрузчик, который отвечает по-разному: страницей или ошибкой."""
    def __init__(self, *answers) -> None:
        self.answers, self.last = list(answers), {}

    async def get(self, url: str, use_cache: bool = True, patient: bool = False) -> str:
        x = self.answers.pop(0)
        if isinstance(x, Exception):
            raise x
        return x


@pytest.mark.parametrize(("answers", "trouble", "words"), [
    ([BlockedError("HTTP 403")], "blocked", ["не пускает", "прокси России"]),
    ([ConnectionError("нет сети")], "net", ["не отвечает", "нужен прокси"]),
    ([LookupError("404")], "gone", ["больше нет", "поправьте запрос"]),
    (["<html><p>Подтвердите, что вы человек</p></html>"], "blank", ["объявлений в ней не видно", "нужен файл"]),
    (["<html><p>Ничего не найдено</p></html>"], "", ["ничего не продают"]),
    ([search_page([card(str(i), "iPhone", None, address="") for i in range(100, 110)]), ITEM_PAGE], "markup",
     ["не читается: цена, место", "поменял страницу"]),
    ([search_page([card(str(i), "iPhone", 5) for i in range(100, 110)]), LookupError("404"), LookupError("404")], "", ["уже сняли"]),
    ([search_page([card(str(i), "iPhone", 5) for i in range(100, 110)]), "<html></html>"], "", ["прочитать её не вышло"])])
async def test_doctor_explains_every_trouble(answers, trouble, words):
    c = await doctor.examine("avito", Broken(*answers), "Мой <поиск>", AV)
    text = doctor.report([c], 0, [])
    assert c.trouble == trouble and all(w in text for w in words), text
    assert "<поиск>" not in text and ("есть что поправить" in text) is bool(trouble)
    assert "Прокси, похоже, заблокированы" in doctor.report([c], 2, []) or trouble != "blocked"


async def test_dossier_has_no_secrets():
    page = search_page([card("100", "iPhone", 5)]) + "<p>Ваш IP 91.12.33.4, ключ 42:SECRET, прокси http://u:p@1.2.3.4:80</p>"
    c = await doctor.examine("avito", Broken(page, ITEM_PAGE), "Поиск", AV)
    z = zipfile.ZipFile(io.BytesIO(doctor.dossier([c], doctor.report([c], 1, []), ["42:SECRET", "http://u:p@1.2.3.4:80", ""])))
    everything = "".join(z.read(n).decode() for n in z.namelist())
    assert "iPhone" in everything
    for secret in ("91.12.33.4", "SECRET", "u:p@", "1.2.3.4"):
        assert secret not in everything


# ------------------------------------------------------------------ память

def test_browser_is_off_on_a_small_plan(monkeypatch):
    for limit, roomy in ((256 << 20, False), (1 << 30, True), (None, True)):
        monkeypatch.setattr(F, "memory_limit", lambda limit=limit: limit)
        assert F.Fetcher([], "auto").roomy is roomy


async def test_small_plan_does_not_start_browser_on_block(monkeypatch):
    monkeypatch.setattr(F, "memory_limit", lambda: 256 << 20)
    f = F.Fetcher([], "auto", request_gap=0)

    async def blocked(url, proxy):
        return F.FetchResult("", 403, "http")

    async def browser(url, proxy):
        raise AssertionError("браузер запускать нельзя")
    f.http.fetch, f.browser.fetch = blocked, browser
    with pytest.raises(BlockedError):
        await f.get("https://www.avito.ru/x")
    assert f.stats["browser"] == 0


def test_types_are_built_on_demand():
    """Лишняя сотня мегабайт не вернулась: до первого обращения типы Telegram не собраны, а при обращении — работают."""
    code = """
import avitobot, sys
from aiogram import types as T, methods as M, Bot
from pydantic import BaseModel
models = [x for x in (getattr(T, n) for n in T.__all__) if isinstance(x, type) and issubclass(x, BaseModel)]
ready = [x for x in models if x.__pydantic_complete__]
assert len(ready) < 60, len(ready)
kb = T.InlineKeyboardMarkup(inline_keyboard=[[T.InlineKeyboardButton(text='a', web_app=T.WebAppInfo(url='https://x'))]])
m = M.SendMessage(chat_id=1, text='x', reply_markup=kb)
assert m.model_dump(exclude_none=True)['reply_markup']['inline_keyboard'][0][0]['web_app']['url'] == 'https://x'
b = Bot('1:' + 'a' * 35)
r = b.session.check_response(b, m, 200, '{"ok":true,"result":{"message_id":5,"date":1,"chat":{"id":1,"type":"private"},"text":"x","reply_markup":{"inline_keyboard":[[{"text":"a","url":"https://y"}]]}}}')
assert r.result.message_id == 5 and r.result.reply_markup.inline_keyboard[0][0].url == 'https://y'
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-1500:]


def test_every_telegram_method_we_use_builds():
    """Каждый метод и тип aiogram, который бот импортирует, собирается сам — иначе ошибка вылезла бы только в чате."""
    from aiogram import methods as M
    from aiogram import types as T
    from pydantic import BaseModel
    for module in (T, M):
        for name in module.__all__:
            cls = getattr(module, name)
            if isinstance(cls, type) and issubclass(cls, BaseModel):
                cls.model_rebuild()
                assert cls.__pydantic_complete__, name
