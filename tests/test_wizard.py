"""Мастер создания отслеживания, владелец, приглашения, админка — всё через бота."""
import json
from datetime import datetime

import pytest
from aiogram.types import User

from avitobot.app import build_dispatcher
from avitobot.bot import wizard_logic as W
from avitobot.config import Settings
from avitobot.db import repo
from avitobot.monitor.service import Monitor
from avitobot.runtime import Runtime, parse_proxy_lines

from .fixtures import card, drom_card, drom_page, search_page
from .test_bot import buttons, cb_update, msg_update


@pytest.fixture
async def env(db, bot, fake_session, fetcher, cfg):
    monitor = Monitor(bot, fetcher, cfg)
    rt = Runtime(cfg)
    await rt.load()
    rt.on_proxies_changed = lambda p: None
    dp = build_dispatcher(cfg, monitor, rt)

    async def send(update):
        await dp.feed_update(bot, update)
    return send, fake_session, fetcher, monitor, rt


def wizard_screen(s) -> dict:
    """Последнее состояние сообщения мастера (новое или отредактированное)."""
    return [p for n, p in s.calls if n in {"SendMessage", "EditMessageText"} and "reply_markup" in p][-1]


def press(s, text_part: str) -> str:
    screen = wizard_screen(s)
    btn = next(b for b in buttons(screen) if text_part in b["text"])
    return btn["callback_data"]


async def test_avito_wizard_end_to_end(env):
    send, s, fetcher, monitor, rt = env
    await send(msg_update("➕ Новое отслеживание"))
    assert "Где будем искать?" in wizard_screen(s)["text"]
    await send(cb_update(press(s, "Авито")))
    assert "Шаг 2 из 7" in wizard_screen(s)["text"]
    await send(cb_update(press(s, "Телефоны")))
    await send(msg_update("iphone 13 pro"))             # запрос — просто текстом
    assert "Город" in wizard_screen(s)["text"] and "iphone 13 pro" in wizard_screen(s)["text"]
    await send(msg_update("Нижний Новгород"))           # город текстом
    await send(msg_update("20к-60000"))                 # цена текстом
    screen = wizard_screen(s)["text"]
    assert "Доп. фильтры" in screen and "20 000 – 60 000 ₽" in screen
    await send(cb_update(press(s, "Только с Авито Доставкой")))
    # копии, магазины и неисправные уже отсеивает фильтр шлака — лишних кнопок нет; свои стоп-слова — текстом
    assert not any("Без копий" in b["text"] for b in buttons(wizard_screen(s)))
    await send(msg_update("витрина, восстановленный"))
    assert "Стоп-слова: витрина, восстановленный" in wizard_screen(s)["text"]
    await send(cb_update(press(s, "дешевле рынка")))
    await send(cb_update(press(s, "Далее")))
    confirm = wizard_screen(s)["text"]
    assert "Всё готово" in confirm
    assert ("https://www.avito.ru/nizhniy_novgorod/telefony?q=iphone+13+pro&amp;pmin=20000&amp;pmax=60000&amp;d=1&amp;s=104"
            in confirm)
    await send(cb_update(press(s, "10 мин")))
    await send(cb_update(press(s, "Со звуком")))        # → без звука
    await send(msg_update("Айфон для мамы"))            # название текстом

    url = "https://www.avito.ru/nizhniy_novgorod/telefony?q=iphone+13+pro&pmin=20000&pmax=60000&d=1&s=104"
    fetcher.pages[url] = search_page([card("1", "iPhone 13 Pro", 55000), card("2", "iPhone 13 Pro Max", 59000)])
    s.clear()
    await send(cb_update(_save_btn()))
    search = (await repo.list_searches(1))[0]
    assert search.name == "Айфон для мамы" and search.url == url and search.site == "avito"
    assert search.interval == 600 and search.silent and search.below_market == 10
    assert search.exclude_words == "витрина, восстановленный"
    assert (search.min_price, search.max_price) == (20000, 60000)
    assert search.initialized and search.last_count == 2
    texts = s.texts()
    assert any("запущен" in t and "<b>2</b> объявлений" in t for t in texts)
    assert any("Самые свежие" in t for t in texts)


def _save_btn() -> str:
    from avitobot.bot.handlers.wizard import WZ
    return WZ(a="save").pack()


async def test_drom_wizard_with_car_filters_and_model_fallback(env):
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/new"))
    await send(cb_update(press(s, "Дром")))
    assert "Марка" in wizard_screen(s)["text"]
    await send(msg_update("тойота"))
    assert "Toyota" in wizard_screen(s)["text"] and "Модель" in wizard_screen(s)["text"]
    await send(msg_update("Land Cruiser Prado"))
    await send(cb_update(press(s, "Москва")))
    await send(cb_update(press(s, "до 5 млн")))
    await send(msg_update("2015-2020"))
    car_screen = wizard_screen(s)["text"]
    assert "Параметры авто" in car_screen and "2015–2020 г." in car_screen
    await send(cb_update(press(s, "АКПП")))
    await send(cb_update(press(s, "Дизель")))
    await send(cb_update(press(s, "Пробег")))        # до 50 тыс
    await send(cb_update(press(s, "Пробег")))        # до 100 тыс
    await send(cb_update(press(s, "Без битых")))
    await send(cb_update(press(s, "Далее")))
    confirm = wizard_screen(s)["text"]
    assert "https://auto.drom.ru/region77/toyota/land_cruiser_prado/?maxprice=5000000&amp;minyear=2015&amp;maxyear=2020" in confirm
    assert "пробег до 100 тыс км" in confirm and "без битых" in confirm

    # такой модели «нет» в адресах Дрома → бот сам ищет по марке и фильтрует по названию
    brand_url = "https://auto.drom.ru/region77/toyota/?maxprice=5000000&minyear=2015&maxyear=2020"
    fetcher.pages[brand_url] = drom_page([
        drom_card("50000001", "Toyota Land Cruiser Prado, 2017", 4_100_000, ["2.8 л", "дизель", "АКПП", "4WD", "90 тыс. км"]),
        drom_card("50000002", "Toyota Camry, 2018", 2_100_000, ["2.5 л", "бензин", "АКПП", "передний", "60 тыс. км"]),
    ])
    await send(cb_update(_save_btn()))
    search = (await repo.list_searches(1))[0]
    assert search.site == "drom" and search.url == brand_url
    assert search.include_words == "land cruiser prado"
    flt = json.loads(search.car_filters)
    assert flt == {"year_min": 2015, "year_max": 2020, "gearbox": ["auto"], "fuel": ["diesel"],
                   "mileage_max": 100_000, "no_damaged": True}

    # новое объявление: подходящее приходит, неподходящее отсеивается фильтрами
    s.clear()
    fetcher.pages[brand_url] = drom_page([
        drom_card("50000003", "Toyota Land Cruiser Prado, 2019", 4_900_000, ["2.8 л", "дизель", "АКПП", "4WD", "40 тыс. км"]),
        drom_card("50000004", "Toyota Land Cruiser Prado, 2016", 3_500_000, ["2.7 л", "бензин", "АКПП", "4WD", "150 тыс. км"]),
        drom_card("50000001", "Toyota Land Cruiser Prado, 2017", 4_100_000, ["2.8 л", "дизель", "АКПП", "4WD", "90 тыс. км"]),
    ])
    res = await monitor.check(await repo.get_search(search.id))
    assert res.new == 2 and res.sent == 1
    caption = s.sent("SendPhoto")[0]["caption"]
    assert "Prado, 2019" in caption and "⚙️ 2.8 л, дизель" in caption
    assert "Открыть на Дроме" in [b["text"] for b in buttons(s.sent("SendPhoto")[0])][0]


async def test_edit_search_via_wizard_rebuilds_url(env):
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/new"))
    await send(cb_update(press(s, "Авито")))
    await send(cb_update(press(s, "Все категории")))
    await send(msg_update("ps5"))
    await send(cb_update(press(s, "Москва")))
    await send(cb_update(press(s, "Любая цена")))
    await send(cb_update(press(s, "Далее")))
    url = "https://www.avito.ru/moskva?q=ps5&s=104"
    fetcher.pages[url] = search_page([card("1", "PS5", 40000)])
    await send(cb_update(_save_btn()))
    search = (await repo.list_searches(1))[0]
    assert search.url == url and search.initialized

    # «🧩 Параметры» → тот же мастер, сразу на экране проверки
    s.clear()
    await send(cb_update(f"se:params:{search.id}:0"))
    assert "Изменение отслеживания" in wizard_screen(s)["text"]
    await send(cb_update(press(s, "Цена")))
    await send(msg_update("до 35000"))
    await send(cb_update(press(s, "Далее")))
    await send(cb_update(_save_btn()))
    edited = await repo.get_search(search.id)
    assert edited.url == "https://www.avito.ru/moskva?q=ps5&pmax=35000&s=104"
    assert not edited.initialized  # новая выдача запомнится заново, без лишних уведомлений
    assert await repo.count_searches(1) == 1

    # кнопка «💰 Цена» в карточке тоже перестраивает ссылку
    await send(cb_update(f"se:price:{search.id}:0"))
    await send(msg_update("10000-30000"))
    edited = await repo.get_search(search.id)
    assert edited.url == "https://www.avito.ru/moskva?q=ps5&pmin=10000&pmax=30000&s=104"

    # аналитика, последние, копия, звук
    s.clear()
    await send(cb_update(f"se:stats:{search.id}:0"))
    await send(cb_update(f"se:last:{search.id}:0"))
    texts = s.texts()
    assert any("Аналитика" in t for t in texts) and any("Последние объявления" in t for t in texts)
    await send(cb_update(f"se:silent:{search.id}:0"))
    assert (await repo.get_search(search.id)).silent
    await send(cb_update(f"se:dup:{search.id}:0"))
    assert "(копия)" in wizard_screen(s)["text"]


async def test_wizard_back_cancel_and_link(env):
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/new"))
    await send(cb_update(press(s, "Авито")))
    await send(cb_update(press(s, "Назад")))
    assert "Где будем искать?" in wizard_screen(s)["text"]
    await send(cb_update(press(s, "Отмена")))
    assert "отменено" in s.texts()[-1]
    # ссылка вместо мастера
    await send(msg_update("/new"))
    await send(cb_update(press(s, "готовая ссылка")))
    await send(msg_update("https://auto.drom.ru/region54/lada/vesta/"))
    search = (await repo.list_searches(1))[0]
    assert search.site == "drom" and search.name == "Lada (ВАЗ) Vesta · Новосибирск"


def test_wizard_logic_names_and_steps():
    d = {"site": "avito", "cat": "avtomobili"}
    assert "car" in W.steps(d)
    assert W.default_name({"site": "avito", "query": "велосипед", "pmax": 15000, "city": "kazan"}) == \
        "велосипед · до 15 тыс · Казань"
    assert W.default_name({"site": "drom", "brand_name": "Kia", "model_name": "Rio", "region": 16}) == "Kia Rio · Казань"
    assert W.parse_year_range("2012-2018") == (2012, 2018)
    assert W.parse_year_range("от 2015") == (2015, None)
    assert W.parse_year_range("до 2010") == (None, 2010)


async def test_zero_config_owner_invite_and_admin_panel(db, bot, fake_session, fetcher, tmp_path):
    cfg = Settings(BOT_TOKEN="42:TEST", DATA_DIR=str(tmp_path), _env_file=None)   # только токен
    rt = Runtime(cfg)
    await rt.load()
    rt.on_proxies_changed = lambda p: None
    monitor = Monitor(bot, fetcher, cfg)
    dp = build_dispatcher(cfg, monitor, rt)
    s = fake_session

    await dp.feed_update(bot, msg_update("/start"))          # первый — владелец
    assert rt.owner_id == 1 and rt.is_private
    stranger = User(id=7, is_bot=False, first_name="Чужой")
    s.clear()
    await dp.feed_update(bot, msg_update("/start", user=stranger))
    assert "закрытый бот" in s.texts()[0]
    assert any("Заявка на доступ" in t for t in s.texts())
    s.clear()
    await dp.feed_update(bot, msg_update("привет", user=stranger))   # не отвечает каждый раз — не спамит
    assert s.texts() == []

    # владелец открывает админку и получает одноразовую ссылку
    await dp.feed_update(bot, msg_update("/admin"))
    assert "Администрирование" in s.texts()[-1] and "закрытый" in s.texts()[-1]
    s.clear()
    await dp.feed_update(bot, cb_update("adm:inv:"))
    link_text = s.sent("EditMessageText")[-1]["text"]
    code = next(iter(rt.active_invites()))
    assert f"https://t.me/test_bot?start=inv_{code}" in link_text and "одного" in link_text
    friend = User(id=8, is_bot=False, first_name="Приглашённый")
    s.clear()
    await dp.feed_update(bot, msg_update(f"/start inv_{code}", user=friend))
    assert "Приглашение принято" in s.texts()[1]
    assert any("По приглашению зашёл" in t for t in s.texts())
    assert (await repo.get_user(8)).is_allowed

    # та же ссылка второй раз не работает
    s.clear()
    await dp.feed_update(bot, msg_update(f"/start inv_{code}", user=User(id=10, is_bot=False, first_name="Хитрый")))
    assert "уже использована" in s.texts()[0]
    assert not (await repo.get_user(10)).is_allowed

    # отклонённого бот игнорирует полностью, а его поиски не проверяются
    request = next(p for p in s.sent("SendMessage") if p["chat_id"] == 1 and "Заявка" in p["text"])
    reject = [b for b in buttons(request) if "Отклонить" in b["text"]][0]
    await dp.feed_update(bot, cb_update(reject["callback_data"]))
    assert 10 in rt.banned
    s.clear()
    await dp.feed_update(bot, msg_update("/start", user=User(id=10, is_bot=False, first_name="Хитрый")))
    assert s.calls == []

    # прокси добавляются из любого формата и сохраняются в базе
    await dp.feed_update(bot, cb_update("adm:pxadd:"))
    await dp.feed_update(bot, msg_update("1.2.3.4:8000:user:pass\nuser:pw@5.6.7.8:3128\nмусор"))
    assert rt.proxies == ["http://user:pass@1.2.3.4:8000", "http://user:pw@5.6.7.8:3128"]
    rt2 = Runtime(cfg)
    await rt2.load()
    assert rt2.proxies == rt.proxies and rt2.owner_id == 1 and rt2.banned == {10}

    # пользователи: забрать доступ — поиски встают на паузу
    await repo.create_search(8, "x", "https://www.avito.ru/moskva", 300)
    await dp.feed_update(bot, cb_update("adm:ua:8"))
    assert not (await repo.get_user(8)).is_allowed
    assert await repo.due_searches(datetime(2100, 1, 1)) == []
    await dp.feed_update(bot, cb_update("adm:ua:8"))           # вернули доступ — отслеживание продолжается
    assert [x.user_id for x in await repo.due_searches(datetime(2100, 1, 1))] == [8]


def test_parse_proxy_lines():
    ok, bad = parse_proxy_lines("socks5://1.1.1.1:1080, 2.2.2.2:80\nuser:pass:3.3.3.3:8080\nfoo")
    assert ok == ["socks5://1.1.1.1:1080", "http://2.2.2.2:80", "http://user:pass@3.3.3.3:8080"]
    assert bad == ["foo"]


async def test_auto_migration_adds_new_columns(tmp_path):
    import sqlite3

    from avitobot.db import session as db_session
    path = tmp_path / "old.sqlite3"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE searches (id INTEGER PRIMARY KEY, user_id BIGINT, name VARCHAR(80), url TEXT)")
    con.execute("INSERT INTO searches (user_id, name, url) VALUES (1, 'old', 'https://www.avito.ru/moskva')")
    con.commit()
    con.close()
    await db_session.init_db(f"sqlite+aiosqlite:///{path}")
    con = sqlite3.connect(path)
    cols = {row[1] for row in con.execute("PRAGMA table_info(searches)")}
    site = con.execute("SELECT site, silent FROM searches").fetchone()
    con.close()
    await db_session.close_db()
    assert {"site", "spec", "car_filters", "silent", "junk", "junk_total"} <= cols
    assert site == ("avito", 0)
