"""От объявления до покупки: все фото, осмотр, проверка на обман, звук у выгодных, итог."""
from __future__ import annotations

import json
from urllib.parse import quote

import pytest
from aiogram.exceptions import TelegramBadRequest

from avitobot import prefs as P
from avitobot.avito.parser import Listing, parse_item_page
from avitobot.db import repo
from avitobot.drom.parser import parse_item_page as parse_drom_page
from avitobot.monitor.judge import Judge

from .fixtures import DROM_ITEM_PAGE, ITEM_PAGE, card, search_page
from .test_bot import buttons, cb_update, env, msg_update  # noqa: F401 — env нужен как фикстура
from .test_web import phones, tracked, web  # noqa: F401

URL = "https://www.avito.ru/moskva/telefony?q=iphone+13&s=104"
IMG = "https://00.img.avito.st/image/1/"


async def own(uid: int = 1) -> tuple[int, dict]:
    """Отслеживание с двенадцатью телефонами: (номер, объявления по id)."""
    s = await repo.create_search(uid, "iPhone 13", URL, 300, initialized=True)
    listings = [Listing(str(100 + i), "iPhone 13 128 ГБ", f"https://www.avito.ru/moskva/telefony/x_{100 + i}", 45000 + i * 500,
                        description="Состояние отличное, коробка", image_url=f"{IMG}{i}.jpg") for i in range(12)]
    await repo.add_items(s.id, listings, notified=True)
    return s.id, await repo.known_items(s.id, [l.item_id for l in listings])


# ------------------------------------------------------------------ фото

def state_page(media: list, **near) -> str:
    data = {"@avito/item": {"recommendations": {"item": {"images": [{"640x480": IMG + "alien.jpg"}] * 3}},
                            "buyerItem": {"seller": {"avatars": [{"100x100": IMG + "face.jpg"}]}, "galleryInfo": {"media": media}} | near}}
    return ITEM_PAGE.replace("</body>", f"<script>window.__initialData__ = {json.dumps(quote(json.dumps(data)))};</script></body>")


def test_avito_photos_from_page_data():
    media = [{"urls": {"140x105": f"{IMG}s{i}.jpg", "1280x960": f"{IMG}b{i}.jpg", "3000x2000": f"{IMG}huge{i}.jpg"}} for i in range(3)]
    l = parse_item_page(state_page(media), "https://www.avito.ru/moskva/telefony/x_1")
    assert l.images == [f"{IMG}b{i}.jpg" for i in range(3)]                 # крупные, свои, без аватара и чужих объявлений
    many = [{"640x480": f"{IMG}{i}.jpg"} for i in range(50)]
    assert len(parse_item_page(state_page(many), "https://www.avito.ru/moskva/telefony/x_1").images) == 20


def test_avito_photos_other_ways():
    url = "https://www.avito.ru/moskva/telefony/x_1"
    assert parse_item_page(ITEM_PAGE, url).images == [IMG + "big.jpg"]                                      # есть только главное
    dom = "".join(f'<div data-marker="image-frame/image-wrapper" data-url="{IMG}{i}.jpg"></div>' for i in (1, 2, 2))
    assert parse_item_page(ITEM_PAGE.replace("</body>", f"<div data-marker='item-view/gallery'>{dom}</div></body>"), url).images == [
        IMG + "1.jpg", IMG + "2.jpg"]
    ld = json.dumps({"@type": "Product", "image": [IMG + "a.jpg", {"contentUrl": IMG + "b.jpg"}, "javascript:alert(1)"]})
    page = ITEM_PAGE.replace("</body>", f'<script type="application/ld+json">{ld}</script></body>')
    assert parse_item_page(page, url).images == [IMG + "a.jpg", IMG + "b.jpg"]
    for broken in ('"%7B"', '"не json"', '"[[[[]]]]"'):
        page = ITEM_PAGE.replace("</body>", f"<script>window.__initialData__ = {broken};</script></body>")
        assert parse_item_page(page, url).images == [IMG + "big.jpg"]


def test_drom_photos():
    url = "https://moscow.drom.ru/toyota/camry/1.html"
    big = [f"https://s.auto.drom.ru/photo/v2/{i}/gen1200.jpg" for i in range(4)]
    shots = "".join(f'<a href="{u}"><img src="https://s.auto.drom.ru/small.jpg"></a>' for u in big) + '<a href="/toyota/">Все</a>'
    page = DROM_ITEM_PAGE.replace("<table>", f'<div data-ftid="bull-page_bull-gallery_thumbnails">{shots}</div><table>')
    assert parse_drom_page(page, url).images == big
    assert parse_drom_page(DROM_ITEM_PAGE, url).images == ["https://s.auto.drom.ru/photo/big.jpg"]


async def test_album_in_chat(env, monkeypatch):  # noqa: F811
    send, s, fetcher, _ = env
    await send(msg_update("/start"))
    _, items = await own()
    item = items["100"]
    photos = [f"{IMG}{i}.jpg" for i in range(12)]
    full = repo.item_to_listing(item)
    full.images = photos
    await repo.save_full_item(item.id, full)
    assert repo.photos_of((await repo.get_item(item.id))[0]) == photos

    media = [{"640x480": u} for u in photos]
    fetcher.pages[item.url] = state_page(media)
    s.clear()
    await send(cb_update(f"it:full:{item.id}"))
    assert any("Все фото (12)" in b["text"] for b in buttons(s.sent("SendMessage")[-1]))
    s.clear()
    await send(cb_update(f"it:photos:{item.id}"))
    album = s.sent("SendMediaGroup")[0]["media"]
    assert len(album) == 10 and album[0]["media"] == photos[0] and "10 из 12" in album[0]["caption"]

    s.clear()
    await send(cb_update(f"it:photos:{items['101'].id}"))                   # фото одно — просто картинка
    assert s.sent("SendPhoto") and not s.sent("SendMediaGroup")

    async def refuse(self, bot, method, timeout=None):
        if type(method).__name__ == "SendMediaGroup":
            raise TelegramBadRequest(method=method, message="Bad Request: failed to get HTTP URL content")
        return await original(self, bot, method, timeout)
    original = type(s).make_request
    monkeypatch.setattr(type(s), "make_request", refuse)
    s.clear()
    await send(cb_update(f"it:photos:{item.id}"))
    assert "не отдал фото" in s.texts()[-1] and buttons(s.sent("SendMessage")[-1])[0]["url"] == item.url


# ------------------------------------------------------------------ сделка в чате

async def test_look_over_and_buy_in_chat(env):  # noqa: F811
    send, s, _, _ = env
    await send(msg_update("/start"))
    sid, items = await own()
    await send(cb_update(f"it:fav:{items['100'].id}"))
    fav = (await repo.list_favorites(1))[0]

    s.clear()
    await send(cb_update(f"fv:open:{fav.id}"))                             # «Открыть сделку» в напоминании
    assert "Этап" in s.texts()[-1] and len(await repo.list_favorites(1)) == 1

    s.clear()
    await send(cb_update(f"dl:look:{fav.id}:"))
    assert "Что проверить на встрече" in s.texts()[-1] and "IMEI" in s.texts()[-1] and "Проверено 0" in s.texts()[-1]
    await send(cb_update(f"dl:tick:{fav.id}:imei"))
    await send(cb_update(f"dl:tick:{fav.id}:lock"))
    assert "Проверено 2" in s.texts()[-1] and (await repo.get_favorite(1, fav.id)).looked == "imei,lock"
    await send(cb_update(f"dl:tick:{fav.id}:imei"))
    assert (await repo.get_favorite(1, fav.id)).looked == "lock"
    await send(cb_update(f"dl:open:{fav.id}:"))
    assert "Осмотр: проверено 1" in s.texts()[-1]

    s.clear()
    await send(cb_update(f"dl:stage:{fav.id}:bought"))
    done = s.sent("SendMessage")[-1]
    assert "С покупкой" in done["text"] and "3 000 ₽" in done["text"] and "за такой же" in done["text"]     # 45 000 против 48 000
    stop = buttons(done)[0]
    assert "Остановить" in stop["text"]
    await send(cb_update(stop["callback_data"]))
    assert not (await repo.get_search(sid)).is_active and "Больше не искать" not in s.texts()[-1]
    s.clear()
    await send(cb_update(f"dl:stage:{fav.id}:bought"))                      # второй раз не поздравляем
    assert not any("С покупкой" in t for t in s.texts())


async def test_car_checks_in_chat(env):  # noqa: F811
    send, s, _, _ = env
    await send(msg_update("/start"))
    await repo.add_favorite(1, "d77", "Toyota Camry, 2019", "https://moscow.drom.ru/toyota/camry/77.html", 2_000_000, None)
    f = (await repo.list_favorites(1))[0]
    s.clear()
    await send(cb_update(f"dl:look:{f.id}:"))
    links = [b["url"] for b in buttons(s.sent("EditMessageText")[-1]) if b.get("url")]
    assert "Холодный запуск" in s.texts()[-1] and len(links) == 3 and len(s.texts()[-1]) < 4096


async def test_check_message_in_chat(env):  # noqa: F811
    send, s, _, _ = env
    await send(msg_update("/start"))
    s.clear()
    await send(msg_update("/check"))
    assert "Проверка на обман" in s.texts()[-1]
    await send(msg_update("оплатите доставку https://avito-dostavka.ru/1 <b>"))
    assert "Похоже на обман" in s.texts()[-1] and "<code>avito-dostavka.ru</code>" in s.texts()[-1]
    s.clear()
    await send(msg_update("https://avito-dostavka.ru/order/5"))             # без всякой просьбы
    assert "Поддельная ссылка" in s.texts()[-1] and not await repo.count_searches(1)
    s.clear()
    await send(msg_update("/check"))
    await send(msg_update("/cancel"))
    await send(msg_update("Да, продаю"))
    assert not any("признаков обмана" in t for t in s.texts())


# ------------------------------------------------------------------ сделка в приложении

async def test_deal_in_app(web, fetcher):  # noqa: F811
    sid = await tracked(web, fetcher)
    item = next(i for i in await repo.recent_items(sid) if i.item_id == "100")
    f = (await web("POST", f"items/{item.id}/fav", {"on": True}))["fav"]
    path = f"deals/{f['id']}"
    d = await web("GET", path)
    assert d["steps"][0]["key"] == "imei" and d["looked"] == [] and d["checks"] == [] and d["vin"] == ""
    assert (await web("PATCH", path, {"looked": ["imei", "чужое", "lock"]}))["looked"] == ["imei", "lock"]
    await web("PATCH", path, {"looked": "imei"}, status=400)
    await web("GET", path, user=2, status=404)

    b = (await web("PATCH", path, {"stage": "bought"}))["bought"]
    assert b["saved"] > 0 and [x["id"] for x in b["searches"]] == [sid]
    assert "bought" not in await web("PATCH", path, {"stage": "bought"})

    await repo.add_favorite(1, "d77", "Toyota Camry", "https://moscow.drom.ru/toyota/camry/77.html", 2_000_000, None)
    car = next(f for f in await repo.list_favorites(1) if f.item_id == "d77")
    d = await web("GET", f"deals/{car.id}")
    assert len(d["checks"]) == 3 and {"vin", "cold"} <= {x["key"] for x in d["steps"]}


async def test_scam_and_photos_in_app(web, fetcher):  # noqa: F811
    r = await web("POST", "scam", {"text": "назовите код из смс"})
    assert r["level"] == "danger" and r["found"][0]["what"] and r["found"][0]["tip"]
    assert (await web("POST", "scam", {"text": "Да, продаю"}))["level"] == "calm"
    for bad in ({}, {"text": ""}, {"text": 5}, {"text": "  "}):
        await web("POST", "scam", bad, status=400)
    sid = await tracked(web, fetcher)
    item = (await repo.recent_items(sid))[0]
    assert (await web("GET", f"items/{item.id}"))["photos"] == [item.image_url]


# ------------------------------------------------------------------ звук

@pytest.mark.parametrize("silent,loud_good,good,muted", [
    (False, False, False, False), (False, True, False, False), (True, False, True, True),
    (True, True, True, False), (True, True, False, True)])
def test_mute_rule(silent, loud_good, good, muted):
    assert P.is_muted(silent, loud_good, good) is muted


def test_sound_cycle():
    seen, silent, loud = [], False, False
    for _ in range(4):
        seen.append(P.sound_of(silent, loud))
        f = P.sound_fields(P.next_sound(silent, loud))
        silent, loud = f["silent"], f["loud_good"]
    assert seen == ["all", "good", "none", "all"]


async def test_only_good_ones_ring(db, bot, fake_session, fetcher, cfg):
    from avitobot.monitor.service import Monitor
    await repo.get_or_create_user(1, "u", "U", True)
    s = await repo.create_search(1, "iPhone 13", URL, 300, silent=True, loud_good=True)
    monitor = Monitor(bot, fetcher, cfg)
    fetcher.pages[URL] = search_page(phones())
    await monitor.check(await repo.get_search(s.id))
    text = "Продаю свой, коробка, чек, не вскрывался"
    new = [card("501", "iPhone 13 128 ГБ", 38000, text), card("502", "iPhone 13 128 ГБ синий", 51700, "Телефон жены")]
    fetcher.pages[URL] = search_page(new + phones())
    fake_session.clear()
    await monitor.check(await repo.get_search(s.id))
    cards = fake_session.sent("SendMessage", "SendPhoto")
    rings = {("38 000" in (p.get("text") or p["caption"])): not p.get("disable_notification") for p in cards}
    assert rings == {True: True, False: False}
    judge = await Judge.build(await repo.get_search(s.id), await repo.get_user(1), cfg)
    risky = Listing("9", "iPhone 13 128 ГБ", "https://www.avito.ru/x_9", 30000, description="Только предоплата, отправлю в другой город")
    assert judge.muted(risky, judge.look(risky))                             # дёшево, но подозрительно — не будим


async def test_sound_buttons_and_new_searches(web):  # noqa: F811
    s = await web("PATCH", "settings/avito", {"silent": True, "loud_good": True})
    assert s["sites"]["avito"]["loud_good"] and not s["sites"]["drom"]["silent"]
