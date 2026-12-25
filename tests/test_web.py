"""Приложение: вход, чужие данные, все запросы экрана и то, что страница собрана целиком."""
from __future__ import annotations

import re
import socket
from datetime import timedelta
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from avitobot.config import Settings
from avitobot.db import repo
from avitobot.monitor.service import Monitor
from avitobot.runtime import Runtime
from avitobot.web import server
from avitobot.web.api import HEAVY_PER_MINUTE

from .conftest import init_data
from .fixtures import DROM_ITEM_PAGE, ITEM_PAGE, card, drom_card, drom_page, search_page

URL = "https://www.avito.ru/moskva/telefony?q=iphone+13&s=104"
STATIC = Path(server.__file__).parent / "static"
JS = {p.name: p.read_text("utf-8") for p in (STATIC / "js").glob("*.js")}
CSS = (STATIC / "css" / "app.css").read_text("utf-8")


class Web:
    """Тот же путь, что у телефона: подпись Telegram → запрос → JSON."""

    def __init__(self, client: TestClient, monitor: Monitor, rt: Runtime) -> None:
        self.client, self.monitor, self.rt = client, monitor, rt

    async def raw(self, method: str, path: str, data=None, user: int = 1, **headers):
        auth = {"Authorization": "tma " + init_data("42:TEST", user)} | headers
        return await self.client.request(method, f"/api/{path}", json=data, headers=auth)

    async def __call__(self, method: str, path: str, data=None, user: int = 1, status: int = 200) -> dict:
        r = await self.raw(method, path, data, user)
        out = await r.json()
        assert r.status == status, f"{method} {path}: {r.status} {out}"
        return out


@pytest.fixture
async def web(db, bot, fetcher, tmp_path):
    cfg = Settings(BOT_TOKEN="42:TEST", DATA_DIR=str(tmp_path), REQUEST_GAP=0, MIN_INTERVAL=60, ADMIN_IDS="1", _env_file=None)
    await repo.get_or_create_user(1, "u", "Хозяин", True)
    await repo.get_or_create_user(2, "v", "Гость", True)
    rt = Runtime(cfg)
    await rt.load()
    monitor = Monitor(bot, fetcher, cfg)
    async with TestClient(TestServer(server.build_app(monitor, rt))) as client:
        yield Web(client, monitor, rt)


def phones(n: int = 12, start: int = 100) -> list[str]:
    return [card(str(start + i), "iPhone 13 128 ГБ", 45000 + i * 500, "Состояние отличное, коробка, чек, не вскрывался") for i in range(n)]


async def tracked(web: Web, fetcher, user: int = 1, cards: list[str] | None = None) -> int:
    """Отслеживание с запомненной выдачей."""
    s = await repo.create_search(user, "iPhone 13", URL, 300)
    fetcher.pages[URL] = search_page(cards or phones() + [card("900", "Чехол для iPhone 13", 500, "Новый чехол")])
    assert (await web.monitor.check(await repo.get_search(s.id), manual=True)).ok
    return s.id


# ------------------------------------------------------------------ вход

async def test_only_signed_and_allowed_people_get_in(web):
    async def code(header: str) -> tuple[int, str]:
        r = await web.client.get("/api/boot", headers={"Authorization": header} if header else {})
        return r.status, (await r.json())["code"]

    assert await code("") == (401, "login")
    assert await code("tma ") == (401, "login")
    assert await code("tma user=%7B%22id%22%3A1%7D&hash=00") == (401, "login")
    assert await code("tma " + init_data("99:OTHER", 1)) == (401, "login")              # подписано чужим ботом
    assert await code("tma " + init_data("42:TEST", 1).replace("%3A1%2C", "%3A2%2C")) == (401, "login")      # подменили id
    assert await code("tma " + init_data("42:TEST", 1, age=25 * 3600)) == (401, "login")
    assert await code("tma " + init_data("42:TEST", 1, age=-3600)) == (401, "login")    # подпись из будущего
    assert await code("tma " + init_data("42:TEST", 777)) == (403, "closed")            # бота не запускал
    assert await repo.get_user(777) is None                                             # и приложение его не завело

    await repo.set_user_allowed(2, False)
    assert await code("tma " + init_data("42:TEST", 2)) == (403, "closed")
    await repo.set_user_allowed(2, True)
    assert (await web("GET", "boot", user=2))["user"] == {"name": "Гость", "admin": False}
    web.rt.banned.add(2)
    assert await code("tma " + init_data("42:TEST", 2)) == (403, "closed")
    assert (await web("GET", "boot"))["user"]["admin"] is True


async def test_every_api_route_needs_login(web):
    for route in web.client.server.app.router.routes():
        path = route.resource.canonical
        if path.startswith("/api/") and route.method != "HEAD":
            r = await web.client.request(route.method, path.replace("{id}", "1"), json={})
            assert r.status == 401, path


async def test_strangers_things_look_missing(web, fetcher):
    sid = await tracked(web, fetcher)
    item = (await repo.recent_items(sid))[0]
    fav = (await web("POST", f"items/{item.id}/fav", {"on": True}))["fav"]
    for method, path in (("GET", f"searches/{sid}"), ("PATCH", f"searches/{sid}"),
                         ("DELETE", f"searches/{sid}"),
                         ("POST", f"searches/{sid}/check"), ("POST", f"searches/{sid}/preview"), ("POST", f"searches/{sid}/export"),
                         ("GET", f"items/{item.id}"),
                         ("POST", f"items/{item.id}/open"), ("POST", f"items/{item.id}/fav"), ("POST", f"items/{item.id}/dislike"),
                         ("POST", f"items/{item.id}/restore"), ("POST", f"items/{item.id}/message"), ("PATCH", f"deals/{fav['id']}"),
                         ("DELETE", f"deals/{fav['id']}")):
        data = {"on": True, "what": "hide", "active": False, "draft": {"query": "x"}}
        await web(method, path, data, user=2, status=404)
    assert (await web("GET", "feed", user=2))["total"] == 0 and (await web("GET", "deals", user=2))["items"] == []
    assert (await repo.get_search(sid)).is_active and len((await web("GET", "deals"))["items"]) == 1


async def test_headers_and_static(web):
    r = await web.client.get("/")
    page = await r.text()
    csp = r.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "unsafe" not in csp and "telegram.org" in csp
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["Cache-Control"] == "no-cache"
    links = re.findall(r'(?:src|href)="(s/[^"]+)"', page)
    assert len(links) >= 2 and "%V%" not in page
    for path in links:
        a = await web.client.get("/" + path)
        assert a.status == 200 and "immutable" in a.headers["Cache-Control"]
    assert (await web.client.get("/s/old/css/app.css")).headers["Cache-Control"] == "no-cache"
    for path in ("/s/x/../server.py", "/s/x/%2e%2e/%2e%2e/config.py", "/s/x/none.js", "/nope", "/api/nope"):
        assert (await web.client.get(path, headers={"Authorization": "tma " + init_data("42:TEST", 1)})).status == 404
    assert (await (await web.client.get("/health")).json())["app"] == "avitobot"


async def test_probe_explains_what_to_fix(web):
    from aiohttp import web as aio
    assert (await server.probe(str(web.client.make_url("/")), 3000)).startswith("✅")

    async def broken(_):
        return aio.Response(status=502)
    other = aio.Application()
    other.router.add_get("/health", broken)
    async with TestServer(other) as s:
        url = str(s.make_url("/"))
        text = await server.probe(url, 3000)
    assert "порт <b>3000</b>" in text and "502" in text
    assert "не отвечает" in await server.probe(url, 3000)                                       # сервер уже выключен


# ------------------------------------------------------------------ лента и объявление

async def test_feed_tabs_search_and_order(web, fetcher):
    sid = await tracked(web, fetcher)
    f = await web("GET", "feed")
    assert f["total"] == 12 and f["counts"]["skipped"] == 1 and f["best"] is None and not any(c["reason"] for c in f["items"])
    skipped = (await web("GET", "feed?tab=skipped"))["items"]
    assert [c["title"] for c in skipped] == ["Чехол для iPhone 13"] and skipped[0]["reason"] and "🧹" not in skipped[0]["reason"]
    cheap = (await web("GET", "feed?sort=cheap"))["items"]
    assert [c["price"] for c in cheap] == sorted(c["price"] for c in cheap)
    assert (await web("GET", "feed?q=чехол&tab=skipped"))["total"] == 1 and (await web("GET", "feed?q=samsung"))["total"] == 0
    assert (await web("GET", f"feed?search={sid}"))["total"] == 12 and (await web("GET", "feed?search=999"))["total"] == 0
    await web("GET", "feed?tab=хакер", status=400)

    # новое и выгодное становится находкой дня
    fetcher.pages[URL] = search_page([card("500", "iPhone 13 128 ГБ", 36000, "Состояние идеальное, коробка, чек"), *phones()])
    await web.monitor.check(await repo.get_search(sid), manual=True)
    f = await web("GET", "feed")
    assert f["fresh"] == 1 and f["best"]["price"] == 36000 and f["best"]["diff"] <= -15
    assert [c["price"] for c in (await web("GET", "feed?tab=deals"))["items"]][:1] == [36000]


async def test_feed_built_during_check_is_not_stale(web, fetcher, monkeypatch):
    """Приложение открыто, пока бот рассылает новинки: после проверки лента обязана их показать."""
    sid = await tracked(web, fetcher)
    deliver = web.monitor._deliver

    async def slow(*a, **kw):
        await web("GET", "feed")
        return await deliver(*a, **kw)
    monkeypatch.setattr(web.monitor, "_deliver", slow)
    fetcher.pages[URL] = search_page([card("500", "iPhone 13 128 ГБ", 43000, "Состояние идеальное, коробка, чек"),
                                      card("501", "iPhone 13 128 ГБ синий", 44000, "Без царапин, чек, комплект"), *phones()])
    assert (await web.monitor.check(await repo.get_search(sid), manual=True)).sent == 2
    assert (await web("GET", "feed"))["fresh"] == 2


async def test_feed_pages(web, fetcher):
    await tracked(web, fetcher, cards=phones(45))
    first, second = await web("GET", "feed"), await web("GET", "feed?offset=30")
    assert first["more"] and len(first["items"]) == 30 and len(second["items"]) == 15 and not second["more"]
    assert len({c["pk"] for c in first["items"] + second["items"]}) == 45


async def test_item_card_message_and_full_page(web, fetcher):
    sid = await tracked(web, fetcher)
    pk = (await repo.recent_items(sid))[0].id
    d = await web("GET", f"items/{pk}")
    assert d["market"]["similar"] and d["score"]["value"] and d["bargain"]["offer"] < d["price"] and not d["full"]
    on = [q["key"] for q in d["questions"] if q["on"]]
    assert on and d["search"] == {"id": sid, "name": "iPhone 13"}
    full = (await web("POST", f"items/{pk}/message", {"keys": on, "style": "full"}))["text"]
    short = (await web("POST", f"items/{pk}/message", {"keys": on[:1], "style": "short"}))["text"]
    assert full.count("•") == len(on) and "•" not in short and short.startswith("Здравствуйте")
    assert "•" not in (await web("POST", f"items/{pk}/message", {"keys": ["взлом"], "style": "full"}))["text"]
    await web("POST", f"items/{pk}/message", {"keys": on, "style": "громко"}, status=400)

    fetcher.pages[d["url"]] = ITEM_PAGE
    opened = await web("POST", f"items/{pk}/open")
    assert opened["full"] and opened["seller"]["name"] == "Иван" and "аккуратно" in opened["text"] and opened["params"]
    assert not opened["stale"] and opened["seller"]["about"] == [] and opened["views"] == "" and not opened["reserved"]
    await repo.update_item(pk, full_at=repo.utcnow() - timedelta(hours=9))
    assert (await web("GET", f"items/{pk}"))["stale"]
    fetcher.pages[d["url"]] = ITEM_PAGE.replace("</body>", '<i data-marker="item-view/total-views">1 204 просмотра</i></body>')
    again = await web("POST", f"items/{pk}/open")
    assert not again["stale"] and again["views"] == "смотрели 1 204 раза"
    await web("GET", "items/999999999999999999999999", status=404)


async def test_hide_and_bring_back(web, fetcher):
    """Скрытое можно вернуть, а возвращённое фильтры больше не трогают."""
    sid = await tracked(web, fetcher)
    pk = next(i.id for i in await repo.recent_items(sid) if i.item_id == "100")
    assert (await web("POST", f"items/{pk}/dislike", {"what": "hide"}))["note"] == "Скрыто"
    assert (await web("GET", "feed"))["total"] == 11 and (await web("GET", f"items/{pk}"))["reason"] == "скрыто"
    await web("POST", f"items/{pk}/restore")
    assert (await web("GET", "feed"))["total"] == 12 and (await web("GET", f"items/{pk}"))["reason"] == ""

    case = (await web("GET", "feed?tab=skipped"))["items"][0]["pk"]
    back = await web("POST", f"items/{case}/restore")
    assert back["rule"]["key"] == "accessory"
    assert (await web("GET", "feed"))["counts"] == {"all": 13, "deals": 0, "dropped": 0, "skipped": 0}
    s = await web("PATCH", f"searches/{sid}", {"rule_off": back["rule"]["key"]})
    assert "accessory" not in s["rules"] and "scam" in s["rules"]

    # вернули — и сняли по своему же стоп-слову: слово новое, а просьба была про это объявление
    await web("PATCH", f"searches/{sid}", {"draft": s["draft"] | {"own_stop": "чехол"}})
    assert (await web("GET", f"items/{case}"))["reason"] == ""


async def test_dislike_tunes_filters(web, fetcher):
    sid = await tracked(web, fetcher, cards=phones() + [card("700", "iPhone 13 витрина", 44000, "Состояние хорошее", seller_id="ab12" * 8)])
    items = {i.item_id: i for i in await repo.recent_items(sid)}
    await web("POST", f"items/{items['100'].id}/dislike", {"what": "seller"}, status=409)          # продавец ещё неизвестен
    d = await web("GET", f"items/{items['700'].id}")
    assert "витрина" in d["words"] and d["seller"]["known"]
    await web("POST", f"items/{items['700'].id}/dislike", {"what": "word", "word": "неттакого"}, status=400)
    await web("POST", f"items/{items['700'].id}/dislike", {"what": "word", "word": "витрина"})
    assert "витрина" in (await repo.get_search(sid)).exclude_words
    await web("POST", f"items/{items['700'].id}/dislike", {"what": "seller"})
    sellers = (await web("GET", "boot"))["settings"]["sellers"]
    assert len(sellers) == 1 and (await web("DELETE", f"sellers/{sellers[0]['id']}"))["sellers"] == []
    await web("POST", f"items/{items['105'].id}/dislike", {"what": "price"})
    assert (await repo.get_search(sid)).max_price < items["105"].price
    assert (await web("GET", "feed"))["total"] == 5


# ------------------------------------------------------------------ отслеживания

async def test_from_phrase_to_tracking(web, fetcher):
    r = await web("POST", "parse", {"text": "айфон 13 до 60к москва"})
    d = r["draft"]
    assert d["site"] == "avito" and d["pmax"] == 60000 and d["place"] == "Москва" and not r["car"] and " · " not in d["auto_name"]
    made = (await web("POST", "searches", {"draft": d}))["items"]
    assert len(made) == 1 and not made[0]["ready"] and made[0]["name"] == d["auto_name"]
    fetcher.pages[made[0]["url"]] = search_page(phones())
    s = await web("POST", f"searches/{made[0]['id']}/check")
    assert s["result"]["ok"] and s["ready"] and s["passed"] == 12 and s["stats"]["median"] and len(s["days"]) == 1 and s["top"]
    boot = await web("GET", "boot")
    assert [x["id"] for x in boot["searches"]] == [s["id"]] and boot["limits"]["searches"] >= 1

    await web("POST", "parse", {"text": "!!!"}, status=400)
    for bad in ({}, {"query": ""}, {"query": "x", "city": "../../etc"}, {"query": "x", "cat": "нет"}, {"query": "x", "pmin": "1"},
                {"query": "x", "pmin": -5}, {"query": "x", "site": "ebay"}, {"query": "x", "junk": "ультра"}, {"query": "x", "car": [1]},
                {"site": "avito", "manual_url": "https://evil.example/avito.ru?q=1"}, {"site": "avito", "manual_url": "https://www.avito.ru.evil.example/moskva"},
                {"site": "drom", "manual_url": URL}, {"site": "drom", "brand": "нет"}, {"site": "drom", "region": 998}, "строка", None):
        assert (await web("POST", "searches", {"draft": bad}, status=400))["error"]
    assert len(await repo.list_searches(1)) == 1


async def test_car_on_both_sites(web, fetcher):
    r = await web("POST", "parse", {"text": "камри от 2018 до 2.5 млн"})
    assert r["car"] and r["draft"]["site"] == "drom" and r["draft"]["car"]["year_min"] == 2018
    other = (await web("POST", "draft", {"site": "avito", "draft": r["draft"]}))["draft"]
    assert other["site"] == "avito" and "camry" in other["query"].lower() and other["pmax"] == 2_500_000
    again = (await web("POST", "draft", {"site": "drom", "draft": other}))["draft"]
    assert again["brand"] == "toyota" and again["model_name"].lower() == "camry"
    made = (await web("POST", "searches", {"draft": r["draft"], "both": True}))["items"]
    assert {m["site"] for m in made} == {"avito", "drom"}
    assert (await web("POST", "draft", {"site": "drom", "draft": "мусор"}))["draft"]["site"] == "drom"


async def test_limit_is_explained(web):
    await web.rt.set_limit("max_searches", 1)
    await web("POST", "searches", {"draft": {"query": "диван"}}, user=2)
    assert "не больше 1" in (await web("POST", "searches", {"draft": {"query": "стол"}}, user=2, status=409))["error"]


async def test_edit_preview_and_save(web, fetcher):
    sid = await tracked(web, fetcher)
    s = await web("GET", f"searches/{sid}")
    p = await web("POST", f"searches/{sid}/preview", {"draft": s["draft"]})
    assert (p["total"], p["passed"], p["changed"]) == (13, 12, False)
    p = await web("POST", f"searches/{sid}/preview", {"draft": s["draft"] | {"below": 10}})
    assert p["passed"] == 0 and p["reasons"][0][1] == 12
    assert (await repo.get_search(sid)).below_market == 0                    # предпросмотр ничего не сохраняет

    new = s["draft"] | {"min_score": 50, "silent": True, "name": "Мой айфон", "interval": 600}
    saved = await web("PATCH", f"searches/{sid}", {"draft": new})
    assert saved["name"] == "Мой айфон" and saved["silent"] and saved["interval"] == 600 and not saved["changed"] and saved["ready"]
    assert saved["draft"]["name"] == "Мой айфон"
    assert not (await web("PATCH", f"searches/{sid}", {"active": False}))["active"]
    await web("PATCH", f"searches/{sid}", {"active": "да"}, status=400)
    await web("DELETE", f"searches/{sid}")
    await web("GET", f"searches/{sid}", status=404)
    assert (await web("GET", "searches"))["items"] == []


async def test_new_url_means_new_memory(web, fetcher):
    d = (await web("POST", "parse", {"text": "iphone 13 до 60к москва"}))["draft"]
    made = (await web("POST", "searches", {"draft": d}))["items"][0]
    fetcher.pages[made["url"]] = search_page(phones())
    await web("POST", f"searches/{made['id']}/check")
    assert (await web("POST", f"searches/{made['id']}/preview", {"draft": d | {"query": "iphone 14"}}))["changed"]
    saved = await web("PATCH", f"searches/{made['id']}", {"draft": d | {"query": "iphone 14"}})
    assert saved["changed"] and not saved["ready"] and saved["days"] == [] and "iphone 14" in saved["name"].lower()


async def test_table_goes_to_chat(web, fetcher, fake_session):
    sid = await tracked(web, fetcher)
    await web("POST", f"searches/{sid}/export")
    assert len(fake_session.sent("SendDocument")) == 1


async def test_estimate_and_links(web, fetcher):
    d = (await web("POST", "parse", {"text": "iphone 13 до 60к москва"}))["draft"]
    await web("POST", "estimate", {"draft": d}, status=404)
    from avitobot.bot import wizard_logic as W
    from avitobot.web.forms import clean_draft
    fetcher.pages[W.build_url(clean_draft(d, 60))] = search_page([*phones(), card("900", "Чехол для iPhone 13", 500, "Чехол")])
    e = await web("POST", "estimate", {"draft": d})
    assert e["total"] == 13 and e["passed"] == 12 and e["stats"]["median"] > e["buy"] and 500 not in e["prices"] and e["best"]
    assert not await repo.list_searches(1)

    assert (await web("POST", "link", {"url": f"вот {URL}"}))["draft"]["manual_url"].startswith("https://www.avito.ru/moskva/telefony")
    fetcher.pages["https://www.avito.ru/moskva/telefony/iphone_12345678"] = ITEM_PAGE
    pk = (await web("POST", "link", {"url": "https://www.avito.ru/moskva/telefony/iphone_12345678"}))["item"]
    assert (await web("GET", f"items/{pk}"))["search"] is None
    fetcher.pages["https://moscow.drom.ru/toyota/camry/51234567.html"] = DROM_ITEM_PAGE
    pk = (await web("POST", "link", {"url": "https://moscow.drom.ru/toyota/camry/51234567.html"}))["item"]
    assert (await web("GET", f"items/{pk}"))["site"] == "drom"
    for bad in ("", "привет", "https://evil.example/", 5):
        await web("POST", "link", {"url": bad}, status=400)


async def test_drom_search_works_the_same(web, fetcher):
    d = (await web("POST", "parse", {"text": "дром камри от 2018 до 3 млн"}))["draft"]
    s = (await web("POST", "searches", {"draft": d}))["items"][0]
    fetcher.pages[s["url"]] = drom_page([drom_card(str(51000000 + i), f"Toyota Camry, {2018 + i % 4}", 2_000_000 + i * 20_000,
                                                   ["2.5 л", "бензин", "АКПП", f"{80 + i} тыс. км"]) for i in range(10)])
    s = await web("POST", f"searches/{s['id']}/check")
    assert s["passed"] == 10 and s["draft"]["brand"] == "toyota" and s["top"][0]["specs"]
    same = await web("PATCH", f"searches/{s['id']}", {"draft": s["draft"]})
    assert not same["changed"] and same["url"] == s["url"]


async def test_site_is_not_hammered(web, fetcher):
    sid = await tracked(web, fetcher)
    for _ in range(HEAVY_PER_MINUTE):
        await web("POST", f"searches/{sid}/check")
    assert "Слишком часто" in (await web("POST", f"searches/{sid}/check", status=429))["error"]
    other = await tracked(web, fetcher, user=2)
    await web("POST", f"searches/{other}/check", user=2)            # лимит у каждого свой


# ------------------------------------------------------------------ сделки и настройки

async def test_deals(web, fetcher):
    sid = await tracked(web, fetcher)
    item = next(i for i in await repo.recent_items(sid) if i.item_id == "100")
    f = (await web("POST", f"items/{item.id}/fav", {"on": True}))["fav"]
    assert f["stage"] == "watch" and f["first"] == item.price and f["pk"] == item.id
    assert (await web("POST", f"items/{item.id}/fav", {"on": True}))["fav"]["id"] == f["id"]      # второй раз — та же сделка
    assert (await web("GET", "boot"))["deals"] == 1 and (await web("GET", f"items/{item.id}"))["fav"]["id"] == f["id"]
    path = f"deals/{f['id']}"
    f = await web("PATCH", path, {"stage": "meet", "note": " Суббота\nБауманская ", "target": item.price - 1000, "remind": "tom"})
    assert (f["stage"], f["note"], f["target"]) == ("meet", "Суббота\nБауманская", item.price - 1000) and f["remind"]
    for bad in ({"stage": "украл"}, {"target": item.price + 1}, {"target": "дёшево"}, {"remind": "вчера"}, {"note": 5}):
        await web("PATCH", path, bad, status=400)
    f = await web("PATCH", path, {"stage": "bought"})
    assert f["target"] is None and f["remind"] is None and f["note"]
    await web("DELETE", path)
    assert (await web("GET", "deals"))["items"] == [] and (await web("GET", f"items/{item.id}"))["fav"] is None


async def test_settings(web):
    s = await web("PATCH", "settings", {"quiet": [23, 8], "digest": 20, "signature": "Аня", "style": "short", "photos": False})
    assert (s["quiet"], s["digest"], s["signature"], s["style"], s["photos"]) == ([23, 8], 20, "Аня", "short", False)
    s = await web("PATCH", "settings/drom", {"junk": "off", "city": 77, "interval": 900, "max_age": 72, "drop": 5, "silent": True,
                                             "deep": False, "stop": "тотал"})
    d, a = s["sites"]["drom"], s["sites"]["avito"]
    assert d["level"] == "off" and d["place"] == "Москва" and d["interval"] == 900 and d["stop"] == "тотал" and not d["deep"]
    assert a["level"] == "strict" and a["interval"] == 300 and a["stop"] == ""                  # у площадок всё своё
    assert (await web("PATCH", "settings/avito", {"junk": ["scam", "shop", "нет такого"]}))["sites"]["avito"]["level"] == "custom"
    for path, bad in (("settings", {"quiet": [25, 1]}), ("settings", {"style": "x"}), ("settings/drom", {"city": 999}),
                      ("settings/avito", {"city": "../x"}), ("settings/avito", {"interval": 1}), ("settings/avito", {"junk": "ультра"})):
        await web("PATCH", path, bad, status=400)
    await web("PATCH", "settings/ebay", {}, status=404)
    t = (await web("POST", "templates", {"text": "Отправите в Казань?"}))["templates"]
    assert t[0]["text"] == "Отправите в Казань?"
    await web("POST", "templates", {"text": " "}, status=400)
    await web("DELETE", f"templates/{t[0]['id']}", user=2)
    assert len((await web("GET", "boot"))["settings"]["templates"]) == 1                       # чужой не удалит
    assert (await web("DELETE", f"templates/{t[0]['id']}"))["templates"] == []


async def test_dictionaries(web):
    assert "Camry" in (await web("GET", "models?brand=toyota"))["items"]
    await web("GET", "models?brand=нет", status=400)
    assert (await web("GET", "places?q=новосиб"))["items"][0]["label"] == "Новосибирск"
    assert (await web("GET", "places?q=нск"))["items"][0]["label"] == "Новосибирск"
    assert (await web("GET", "places?site=drom&q=казан"))["items"][0]["key"] == 16
    assert (await web("GET", "places?q=к"))["items"] == []
    d = (await web("GET", "boot"))["dict"]
    assert all(re.match(r"[\wА-я«]", c["label"]) for c in d["categories"] if c["label"])
    assert set(d["presets"]) == {"avito", "drom"} and d["ideas"] and d["stages"][0]["key"] == "watch"


async def test_broken_request_is_not_500(web, fetcher):
    sid = await tracked(web, fetcher)
    auth = {"Authorization": "tma " + init_data("42:TEST", 1)}
    for route in web.client.server.app.router.routes():
        path = route.resource.canonical
        if not path.startswith("/api/") or route.method not in {"POST", "PATCH"}:
            continue
        path = path.replace("{id}", str(sid)).replace("{site}", "avito")
        odd = '{"draft":5,"text":[],"url":{},"keys":7,"on":"x","what":[],"stage":{},"active":[],"junk":{"a":1}}'
        for raw in ("", "[]", "{", '"x"', "null", odd):
            r = await web.client.request(route.method, path, data=raw, headers=auth)
            assert r.status < 500, (route.method, path, raw, await r.text())
    r = await web.client.post("/api/parse", data=b"x" * 100_000, headers=auth)
    assert r.status == 413


async def test_half_an_emoji_is_dropped(web):
    """Поле с ограничением длины режет смайлик пополам."""
    auth = {"Authorization": "tma " + init_data("42:TEST", 1)}
    r = await web.client.post("/api/parse", data='{"text":"iphone 13 \\ud83d"}', headers=auth)
    assert r.status == 200 and (await r.json())["draft"]["query"] == "iphone 13"
    r = await web.client.post("/api/templates", data='{"text":"Торг будет? \\ud83d"}', headers=auth)
    assert r.status == 200 and (await repo.list_templates(1))[-1].text == "Торг будет?"


# ------------------------------------------------------------------ страница собрана целиком

def test_page_asks_only_for_existing_routes():
    api = (Path(server.__file__).parent / "api.py").read_text("utf-8")
    known = {re.sub(r"\{\w+(?::[^}]*)?\}", "*", p).removeprefix("/api/") for p in re.findall(r'@routes\.\w+\("([^"]+)"\)', api)}
    asked = set()
    for text in JS.values():
        for path in re.findall(r"""api\.(?:get|post|patch|del)\((?:"([^"]+)"|`([^`]+)`)""", text):
            asked.add(re.sub(r"\$\{[^}]+\}", "*", path[0] or path[1]))
    assert len(asked) > 20 and asked <= known, asked - known


def test_modules_fit_together():
    """Каждый import существует, каждая иконка нарисована, каждый экран написан — опечатка здесь стоила бы белого экрана."""
    exported = {}
    for name, text in JS.items():
        exported[name] = set(re.findall(r"export (?:async )?(?:function|const|let) (\w+)", text))
    for name, text in JS.items():
        for names, source in re.findall(r"import \{([^}]+)\} from \"\./(\w+\.js)\"", text):
            for x in names.split(","):
                x = x.strip()
                assert x in exported[source], f"{name}: {x} нет в {source}"
                assert len(re.findall(rf"\b{x}\b", text)) > 1, f"{name}: {x} не используется"
    everything = "\n".join(JS.values())
    icons = set(re.findall(r"(\w+): \"", JS["dom.js"].split("const P = {")[1].split("};")[0]))
    for x in set(re.findall(r"\bicon(?:Btn)?\(\"(\w+)\"", everything)) | set(re.findall(r"icon: \"(\w+)\"", everything)):
        assert x in icons, x
    screens = set(re.findall(r"^views\.(\w+) =", everything, re.M))
    assert set(re.findall(r"\b(?:go|tab)\(\"(\w+)\"", everything)) <= screens, screens


def test_page_has_no_outside_code():
    text = "\n".join([*JS.values(), CSS, (STATIC / "index.html").read_text("utf-8")])
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function", text)
    known = {"www.w3.org", "core.telegram.org", "web.telegram.org"}      # пространство имён, ссылка на описание, адресат postMessage
    hosts = set(re.findall(r"https?://([\w.-]+)", text)) - known
    assert not hosts, hosts
    for font in re.findall(r"url\(\.\./([^)]+)\)", CSS):
        assert (STATIC / font).is_file(), font


async def test_menu_button_follows_the_address(db, bot, fake_session):
    await server.set_menu_button(bot, "")
    assert not fake_session.calls                                   # своей кнопки не ставили — чужую не трогаем
    await server.set_menu_button(bot, "https://bot.example.ru/")
    await server.set_menu_button(bot, "")
    kinds = [p["menu_button"]["type"] for _, p in fake_session.calls]
    assert kinds == ["web_app", "default"]


async def test_no_port_no_server_and_busy_port_is_not_fatal(web, tmp_path):
    def rt(**kw):
        return Runtime(Settings(BOT_TOKEN="42:TEST", DATA_DIR=str(tmp_path), _env_file=None, **kw))
    assert rt(DOMAIN="", PORT="", WEBAPP_URL="").settings.port == 0
    assert await server.start_web(web.monitor, rt(DOMAIN="", PORT="", WEBAPP_URL="")) is None
    assert rt(DOMAIN="my-bot.bothost.ru", PORT="").settings.port == 3000
    assert rt(DOMAIN="http://plain.example").settings.app_url == ""                 # Telegram открывает только https
    assert rt(DOMAIN="my-bot.bothost.ru").settings.app_url == "https://my-bot.bothost.ru/"
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        s.listen()
        assert await server.start_web(web.monitor, rt(DOMAIN="my-bot.bothost.ru", PORT=str(s.getsockname()[1]))) is None
