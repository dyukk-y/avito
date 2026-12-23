"""Приложение на выдуманных данных — посмотреть, как оно выглядит, без Telegram и без Авито.

    python tools/demo_app.py            # напечатает адрес, откройте его в браузере
    python tools/demo_app.py --empty    # как у нового пользователя

База временная, сайты и Telegram подменены, фотографии нарисованы. К настоящему боту отношения не имеет.
"""
from __future__ import annotations

import argparse
import asyncio
import random
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiogram import Bot  # noqa: E402
from aiohttp import web  # noqa: E402

from avitobot import actions as A  # noqa: E402
from avitobot import advisor  # noqa: E402
from avitobot.analysis.junk import RULES  # noqa: E402
from avitobot.avito.parser import Listing  # noqa: E402
from avitobot.config import Settings  # noqa: E402
from avitobot.db import repo  # noqa: E402
from avitobot.db.models import Item  # noqa: E402
from avitobot.db.session import init_db, session  # noqa: E402
from avitobot.monitor.service import Monitor  # noqa: E402
from avitobot.runtime import Runtime  # noqa: E402
from avitobot.web.server import build_app  # noqa: E402
from tests.conftest import FakeFetcher, FakeSession, init_data  # noqa: E402
from tests.fixtures import card, drom_card, drom_page, search_page  # noqa: E402

TOKEN = "42:DEMO"
R = random.Random(7)


# ------------------------------------------------------------------ нарисованные «фотографии»

def picture(kind: str, seed: int) -> str:
    r = random.Random(seed)
    wall, table = r.choice([("#cfd6cf", "#a58a6d"), ("#d8d2c6", "#6f7b86"), ("#bfcad6", "#8c6f55"), ("#e2ddd3", "#9aa39a"), ("#c9c3cf", "#4d5560")])
    body = r.choice(["#23303f", "#e9e6df", "#7d1f2b", "#5b7fa6", "#2e4a3b", "#c7b8d6"])
    x, tilt = r.randint(-26, 26), r.randint(-9, 9)
    scene = f'<rect width="400" height="300" fill="{wall}"/><rect y="205" width="400" height="95" fill="{table}"/>'
    if kind == "car":
        paint = r.choice(["#f1f3f5", "#2b2f36", "#8d949c", "#8f1d24", "#23456e"])
        scene = (f'<rect width="400" height="300" fill="{r.choice(["#b9cbd8", "#c9cfd2", "#d9cdb9"])}"/><rect y="150" width="400" height="60" fill="{r.choice(["#7f8f78", "#8b8378", "#9aa1a8"])}"/>'
                 '<rect y="205" width="400" height="95" fill="#6d7278"/>'
                 f'<g transform="translate({x} 0)"><path d="M48 214q-4-46 48-52l42-34q8-7 24-7h72q18 0 30 11l34 31q56 5 58 42l-4 16H58z" fill="{paint}"/>'
                 '<path d="M116 163l32-26q5-4 14-4h28v30zM202 133h31q12 0 20 7l25 23h-76z" fill="#26313c"/>'
                 '<circle cx="112" cy="222" r="26" fill="#1b1e22"/><circle cx="112" cy="222" r="12" fill="#a9b0b7"/>'
                 '<circle cx="294" cy="222" r="26" fill="#1b1e22"/><circle cx="294" cy="222" r="12" fill="#a9b0b7"/>'
                 '<rect x="336" y="178" width="18" height="9" rx="3" fill="#f7e3a1"/></g>')
    elif kind == "ps":
        scene += (f'<g transform="translate({x} 0) rotate({tilt} 200 160)"><path d="M146 70q54-14 108 0l-10 150q-44 8-88 0z" fill="#f4f5f6"/><path d="M182 68h36l-6 154h-24z" fill="#15181d"/></g>'
                  f'<path d="M{262 + x} 222q30-14 60 0l12 30q-10 12-24-6h-36q-14 18-24 6z" fill="#e9ebee"/><circle cx="{280 + x}" cy="234" r="6" fill="#23303f"/><circle cx="{304 + x}" cy="234" r="6" fill="#23303f"/>')
    else:
        scene += (f'<g transform="translate({x} 0) rotate({tilt} 200 150)"><rect x="142" y="34" width="118" height="232" rx="22" fill="{body}"/>'
                  f'<rect x="154" y="48" width="58" height="58" rx="15" fill="#00000026"/><circle cx="171" cy="65" r="12" fill="#10151b"/><circle cx="195" cy="89" r="12" fill="#10151b"/>'
                  '<circle cx="171" cy="65" r="5" fill="#3d5570"/><circle cx="195" cy="89" r="5" fill="#3d5570"/><rect x="142" y="34" width="118" height="232" rx="22" fill="none" stroke="#ffffff55" stroke-width="3"/></g>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300" preserveAspectRatio="xMidYMid slice">{scene}</svg>'


# ------------------------------------------------------------------ объявления

PLACES = ["Москва, Арбат", "Москва, Бауманская", "Москва, Сокол", "Москва, Марьино", "Химки", "Мытищи", "Москва, Выхино"]
GOOD = ["Состояние отличное, пользовался аккуратно в чехле и со стеклом. Аккумулятор 89%, не вскрывался. Коробка, кабель, чек. "
        "Торг уместен при осмотре. Посмотреть можно вечером после 19.",
        "Телефон в хорошем состоянии, есть мелкие царапины на рамке. Аккумулятор 84%. Face ID, камеры — всё работает.",
        "Продаю, купил новый. Куплен в DNS, чек сохранился. Без торга."]
PHONES = [("iPhone 13 128 ГБ", 0), ("iPhone 13 128 ГБ, синий", -500), ("iPhone 13 128GB", 500), ("Apple iPhone 13 128 ГБ, чёрный", 0),
          ("iPhone 13 256 ГБ", 4500), ("iPhone 13 256GB белый", 5000)]
JUNK = [("Чехол для iPhone 13", 700, "Новый чехол, силикон"), ("iPhone 13 на запчасти", 15000, "Не включается, разбит экран"),
        ("iPhone 13 128 новые в наличии", 46900, "Наш магазин, все цвета в наличии, рассрочка, trade-in, гарантия от магазина"),
        ("iPhone 13 128 ГБ", 24900, "Я в другом городе, отправлю после предоплаты"), ("Куплю iPhone 13", 30000, "Срочный выкуп телефонов")]


def listing(n: int, title: str, price: int, text: str, kind: str, **kw) -> Listing:
    slug = "drom" if kind == "car" else "avito"
    url = (f"https://moscow.drom.ru/toyota/camry/{n}.html" if kind == "car" else f"https://www.avito.ru/moskva/x/item_{n}")
    return Listing(f"d{n}" if kind == "car" else str(n), title, url, price, description=text, image_url=f"/demo/{kind}/{n}.svg", site=slug,
                   address=kw.pop("address", R.choice(PLACES)), date_text=kw.pop("date", ""), **kw)


async def put(search_id: int, l: Listing, hours: float, seen: float = 0.02, notified: bool = True, first: int | None = None, reason: str = "",
              full: bool = False) -> int:
    now = repo.utcnow()
    await repo.add_items(search_id, [l], notified=notified)
    row = (await repo.known_items(search_id, [l.item_id]))[l.item_id]
    if full:
        l.is_full = True
        await repo.save_full_item(row.id, l)
    async with session() as s:
        item = await s.get(Item, row.id)
        item.first_seen, item.last_seen, item.first_price, item.skip_reason = now - timedelta(hours=hours), now - timedelta(hours=seen), first or l.price, reason
        await s.commit()
    return row.id


async def fill() -> None:
    now = repo.utcnow()
    base = dict(initialized=True, checks=214, last_check_at=now - timedelta(minutes=3), last_ok_at=now - timedelta(minutes=3), junk_total=96)

    def spec(text: str) -> dict:
        d = A.draft_from_text(text, user, RT)
        return A.draft_fields(d) | {"site": d["site"]}
    user = await repo.get_user(1)
    made = []
    for text in ("ps5 до 45к москва", "камри от 2018 до 3 млн москва", "iphone 13 до 60к москва"):
        f = spec(text)
        s = await repo.create_search(1, f.pop("name"), f.pop("url"), 300, site=f.pop("site"), **f)
        await repo.update_search(s.id, **base)
        made.append(s.id)
    ps, camry, phone = made

    for i in range(46):
        title, extra = R.choice(PHONES)
        price = round(R.gauss(46500 + extra, 3300) / 500) * 500
        first = price + R.choice([0, 0, 0, 0, 2000, 3500])
        await put(phone, listing(4012300000 + i, title, price, R.choice(GOOD), "phone", seller_type="Частное лицо"), hours=i * 2.7 + R.random(), first=first, notified=i < 30)
    for i, (title, price, text) in enumerate(JUNK * 2):
        await put(phone, listing(4012390000 + i, title, price + i * 100, text, "phone"), hours=i * 3 + 1, notified=False)
    gem = listing(4012399999, "iPhone 13 128 ГБ, зелёный", 37500, "Продаю свой iPhone 13. Состояние идеальное: без сколов и царапин, всегда в чехле и со стеклом. "
                  "Аккумулятор 91%. Не вскрывался и не ремонтировался. Комплект: коробка, кабель, чек. iCloud отвязан, проверка при вас.\n\nПродаю срочно, купил "
                  "новый. Встреча у метро Сокол, вечером или в выходные. Небольшой торг при осмотре.", "phone", address="Москва, Сокол", seller="Марина",
                  seller_type="Частное лицо", seller_rating="4,9 (37 отзывов)", seller_id="u:demo", date="25 минут назад",
                  views=64, views_today=64, seller_since="марта 2015", seller_reply="Отвечает около часа",
                  images=[f"/demo/phone/{4012399999 + i}.svg" for i in range(5)],
                  params={"Модель": "iPhone 13", "Встроенная память": "128 ГБ", "Цвет": "Зелёный", "Состояние": "Отличное", "SIM-карты": "SIM + eSIM"})
    await put(phone, gem, 0.4, first=41000, full=True)
    await repo.add_price_point(gem.item_id, 39500)
    await repo.add_price_point(gem.item_id, 37500)

    for i in range(24):
        year = R.randint(2018, 2021)
        price = round((2_050_000 + (year - 2018) * 190_000 + R.gauss(0, 120_000)) / 5000) * 5000
        await put(camry, listing(51230000 + i, f"Toyota Camry, {year}", price, "", "car", specs=f"2.5 л, бензин, АКПП, передний, {R.randint(48, 160)} тыс. км", address="Москва"),
                  hours=i * 6 + 2, first=price + R.choice([0, 0, 60_000]), notified=i < 12)
    await put(camry, listing(51239999, "Toyota Camry, 2019", 1_350_000, "", "car", specs="2.5 л, бензин, АКПП, не на ходу, после ДТП", address="Тула"), 5, notified=False)
    for i in range(22):
        price = round(R.gauss(38500, 2600) / 500) * 500
        await put(ps, listing(4090100000 + i, R.choice(["PlayStation 5 с дисководом", "Sony PlayStation 5", "PS5 Slim 1 ТБ", "PlayStation 5, 2 геймпада"]), price,
                              "Приставка в отличном состоянии, не вскрывалась, коробка и чек. Проверка при встрече.", "ps", seller_type="Частное лицо"), hours=i * 7 + 1, notified=i < 9)

    f = spec("macbook air m1 до 65к москва")
    mac = (await repo.create_search(1, f.pop("name"), f.pop("url"), 300, site=f.pop("site"), **f)).id
    await repo.update_search(mac, **{**base, "checks": 2100, "created_at": now - timedelta(days=9)})
    for i in range(17):
        shop = i % 5 < 3
        await put(mac, listing(4077700000 + i, "MacBook Air 13 M1 8/256", 52000 + i * 700,
                               "Магазин техники. Гарантия 12 месяцев, рассрочка, trade-in, все цвета в наличии." if shop else "Ноутбук рабочий, коробка и зарядка есть. Стоял на витрине.",
                               "phone", seller_type="Компания" if shop else "Частное лицо"), hours=i * 4 + 1, notified=False,
                  reason=f"🧹 {RULES['shops'].reason}" if shop else "стоп-слово «витрина»")
    await repo.update_search(mac, exclude_words="витрина")
    await advisor.offer(await repo.get_search(mac), user, RT.settings)

    today = now.date()
    for sid, start, end, spread in ((phone, 50500, 47300, 0.05), (camry, 2_150_000, 2_260_000, 0.08), (ps, 41000, 38500, 0.05)):
        for back in range(24, -1, -1):
            m = start + (end - start) * (24 - back) / 24 + (R.gauss(0, start * 0.006) if back else 0)
            await repo.save_market_day(sid, (today - timedelta(days=back)).isoformat(), round(m / 100) * 100, round(m * (1 - spread) / 100) * 100,
                                       round(m * (1 + spread) / 100) * 100, R.randint(38, 50))

    ids = [(await repo.recent_items(phone))[i] for i in (3, 6, 9)] + [(await repo.recent_items(camry))[2]]
    for item, fields in zip(ids, ({"stage": "meet", "note": "Договорились на субботу, 12:00, метро Бауманская", "remind_at": now + timedelta(hours=20)},
                                  {"stage": "wrote"}, {"stage": "watch", "target_price": 42000}, {"stage": "watch"}), strict=True):
        await repo.add_favorite(1, item.item_id, item.title, item.url, item.price, item.image_url, **fields)
    fav = (await repo.list_favorites(1))[-1]
    await repo.update_favorite(fav.id, first_price=(fav.price or 0) + 2500)


class DemoFetcher(FakeFetcher):
    """Любая выдача — правдоподобная страница."""

    async def get(self, url: str, use_cache: bool = True, patient: bool = False) -> str:
        await asyncio.sleep(0.6)
        if "drom.ru" in url:
            return drom_page([drom_card(str(51300000 + i), f"Toyota Camry, {2018 + i % 4}", 1_900_000 + i * 35_000, ["2.5 л", "бензин", "АКПП", f"{90 + i} тыс. км"]) for i in range(18)])
        if "/x/item_" in url:
            raise ConnectionError("демо")
        return search_page([card(str(4055500000 + i), "Велосипед горный Stels", 9000 + (i * 7919) % 9000, "Хорошее состояние, всё работает, торг") for i in range(30)]
                           + [card("4055599999", "Покрышка для велосипеда", 600, "Новая")])


RT: Runtime


async def make(port: int, empty: bool = False) -> tuple[web.AppRunner, str]:
    global RT
    cfg = Settings(BOT_TOKEN=TOKEN, DATA_DIR=tempfile.mkdtemp(prefix="avito-demo-"), REQUEST_GAP=0, ADMIN_IDS="1", _env_file=None)
    await init_db(cfg.database_url)
    await repo.get_or_create_user(1, "demo", "Гость", True)
    RT = Runtime(cfg)
    await RT.load()
    if not empty:
        await fill()
    monitor = Monitor(Bot(TOKEN, session=FakeSession()), DemoFetcher(), cfg)
    app = build_app(monitor, RT)

    async def pic(r: web.Request) -> web.Response:
        return web.Response(text=picture(r.match_info["kind"], int(r.match_info["n"])), content_type="image/svg+xml")
    app.router.add_get("/demo/{kind}/{n:\\d+}.svg", pic)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner, f"http://127.0.0.1:{port}/#tgWebAppData={quote(init_data(TOKEN, 1))}"


async def main() -> None:
    p = argparse.ArgumentParser(description="Приложение на выдуманных данных")
    p.add_argument("--port", type=int, default=8088)
    p.add_argument("--empty", action="store_true", help="как у нового пользователя")
    a = p.parse_args()
    _, url = await make(a.port, a.empty)
    print(url, flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
