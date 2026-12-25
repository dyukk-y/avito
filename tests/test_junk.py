"""🧹 Фильтр шлака и отдельные настройки для Авито и Дрома."""
import json

import pytest

from avitobot import prefs as P
from avitobot.analysis import junk as J
from avitobot.avito.parser import Listing
from avitobot.db import repo
from avitobot.monitor.service import Monitor

from .fixtures import card, drom_card, drom_page, search_page
from .test_bot import buttons, cb_update, msg_update
from .test_wizard import env  # noqa: F401  (фикстура)

URL = "https://www.avito.ru/moskva/telefony?q=iphone+13&s=104"


def L(title: str, price: int | None = 40000, desc: str = "", site: str = "avito", **kw) -> Listing:
    return Listing(item_id=kw.pop("item_id", "1"), title=title, url="https://x", price=price, description=desc,
                   site=site, image_url=kw.pop("image_url", "https://img"), **kw)


AV = J.preset("avito", "strict")
DR = J.preset("drom", "strict")


def test_avito_rules():
    ctx = J.JunkContext(site="avito", query="iphone 13", median=50000)
    ok = L("iPhone 13 128GB, отличное состояние")
    assert J.junk_reason(ok, AV, ctx) == ""
    assert J.junk_reason(L("Айфон 13 128 гб"), AV, ctx) == ""                       # русское написание — то же самое
    assert J.junk_reason(L("Чехол для iPhone 13"), AV, ctx) == "аксессуар/запчасть, а не сам товар"
    assert J.junk_reason(L("Защитное стекло iPhone 13"), AV, ctx) == "аксессуар/запчасть, а не сам товар"
    assert J.junk_reason(L("Куплю iPhone 13 дорого"), AV, ctx) == "«куплю» / выкуп / услуги"
    assert J.junk_reason(L("Ремонт iPhone 13 за час"), AV, ctx) == "«куплю» / выкуп / услуги"
    assert J.junk_reason(L("iPhone 13", desc="Только предоплата, пишите в WhatsApp"), AV, ctx) == "признаки мошенничества"
    assert J.junk_reason(L("iPhone 13", desc="В наличии все цвета! Рассрочка, trade-in"), AV, ctx) == "магазин / перекуп"
    assert J.junk_reason(L("iPhone 13", seller_type="Компания"), AV, ctx) == "магазин / перекуп"
    assert J.junk_reason(L("iPhone 12 128GB"), AV, ctx) == "не по запросу"
    assert J.junk_reason(L("Samsung Galaxy S21"), AV, ctx) == "не по запросу"
    assert J.junk_reason(L("iPhone 13", price=1), AV, ctx) == "без цены / цена-заглушка"
    assert J.junk_reason(L("iPhone 13", price=None), AV, ctx) == "без цены / цена-заглушка"
    assert J.junk_reason(L("iPhone 13", price=15000), AV, ctx) == "подозрительно дёшево"
    assert J.junk_reason(L("iPhone 13 только обмен"), AV, ctx) == "только обмен"
    # «базовый» уровень магазины и «не по запросу» не трогает
    base = J.preset("avito", "base")
    assert J.junk_reason(L("iPhone 12 128GB"), base, ctx) == ""
    assert J.junk_reason(L("iPhone 13", seller_type="Компания"), base, ctx) == ""
    assert J.junk_reason(L("Чехол для iPhone 13"), set(), ctx) == ""
    # ищете чехол — чехлы не отсеиваются
    assert J.junk_reason(L("Чехол для iPhone 13"), AV, J.JunkContext(query="чехол iphone 13")) == ""
    # описание «покупал в магазине, есть чек» — это не магазин
    assert J.junk_reason(L("iPhone 13", desc="Покупал в магазине, есть чек и коробка"), AV, ctx) == ""


def test_drom_rules():
    ctx = J.JunkContext(site="drom", median=2_000_000)
    car = dict(site="drom", specs="2.5 л, бензин, АКПП, 4WD, 90 тыс. км")
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, **car), DR, ctx) == ""
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Салон чистый, не курили", **car), DR, ctx) == ""
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Автокредит, одобрение 99%", **car), DR, ctx) == "автосалон / кредит"
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, seller_type="Компания", **car), DR, ctx) == "автосалон / кредит"
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Продаю без ПТС", **car), DR, ctx) == "проблемы с документами"
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Не на ходу, после ДТП", **car), DR, ctx) == "битый / не на ходу"
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Под заказ из Японии", **car), DR, ctx) == "под заказ / аукцион"
    assert J.junk_reason(L("Toyota Camry, 2018", 600_000, **car), DR, ctx) == "подозрительно дёшево"
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Правый руль", **car), DR, ctx) == ""   # не включено
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Правый руль", **car), DR | {"rhd"}, ctx) == "правый руль"
    # «базовый»: салоны и битые пропускаются, документы — нет
    base = J.preset("drom", "base")
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Автокредит", **car), base, ctx) == ""
    assert J.junk_reason(L("Toyota Camry, 2018", 2_100_000, "Без документов", **car), base, ctx) == "проблемы с документами"


def test_repost_and_dupe_context():
    a = L("iPhone 13 128", 40000, item_id="1", address="Москва, м. Сокол")
    b = L("iPhone 13 128", 40000, item_id="2", address="Москва, м. Сокол")
    assert J.fingerprint(a) == J.fingerprint(b)
    assert J.fingerprint(a) != J.fingerprint(L("iPhone 13 128", 41000, item_id="2", address="Москва, м. Сокол"))
    ctx = J.JunkContext(elsewhere={"9"})
    ctx.remember(a)
    assert J.junk_reason(b, {"repost"}, ctx) == "перевыложено"
    assert J.junk_reason(L("x", item_id="9"), {"dupe"}, ctx) == "уже присылал в другом поиске"


LONG = "Продаю свой телефон, покупал в магазине, чек и коробка на месте, стекло с первого дня, аккумулятор держит весь день."


@pytest.mark.parametrize(("was", "now", "same"), [
    (("u:a", "Продаю свой"), ("u:a", "Срочно, уезжаю"), True),              # тот же продавец
    (("u:a", "Продаю свой"), ("u:b", "Продаю свой"), False),                # другой человек, цена и название совпали
    (("u:a", LONG), ("u:b", LONG[:100] + "…"), True),                       # второй профиль: длинный текст слово в слово
    (("", "Продаю свой, всё работает, коробка"), ("u:b", "Состояние нового, пользовалась жена"), False),
    (("", LONG), ("u:b", LONG), True),
    (("", ""), ("", ""), True)])                                            # Дром: ни продавца, ни описания в карточке нет
def test_same_title_and_price_is_not_yet_a_repost(was, now, same):
    ctx = J.JunkContext()
    ctx.remember(L("iPhone 13, 128 ГБ", 45000, was[1], item_id="1", address="Москва", seller_id=was[0]))
    got = J.junk_reason(L("iPhone 13, 128 ГБ", 45000, now[1], item_id="2", address="Москва", seller_id=now[0]), {"repost"}, ctx)
    assert got == ("перевыложено" if same else "")


def test_levels_and_rules_for():
    assert J.level_of("avito", J.preset("avito", "base")) == "base"
    assert J.level_of("drom", set()) == "off"
    assert J.level_of("drom", {"scam"}) == "custom"
    assert "relevance" in {r.key for r in J.rules_for("avito")} and "dealers" not in {r.key for r in J.rules_for("avito")}
    assert "dealers" in {r.key for r in J.rules_for("avito", auto=True)}
    assert "relevance" not in {r.key for r in J.rules_for("drom")}


async def _monitor_setup(cfg, bot, fetcher, url=URL, site="avito", **fields):
    await repo.get_or_create_user(1, "u", "User", True)
    s = await repo.create_search(1, "s", url, 300, site=site, **fields)
    return Monitor(bot, fetcher, cfg), s.id


async def test_monitor_filters_junk_and_remembers_reason(db, bot, fake_session, fetcher, cfg):
    monitor, sid = await _monitor_setup(cfg, bot, fetcher)
    fetcher.pages[URL] = search_page([card("1", "iPhone 13 128", 40000, address="Москва, м. Сокол")])
    await monitor.check(await repo.get_search(sid))
    fake_session.clear()
    fetcher.pages[URL] = search_page([
        card("1", "iPhone 13 128", 40000, address="Москва, м. Сокол"),
        card("2", "iPhone 13 128", 40000, address="Москва, м. Сокол"),       # перевыложил
        card("3", "Чехол для iPhone 13", 900),
        card("4", "Куплю iPhone 13 дорого", 30000),
        card("5", "iPhone 13 Pro", 52000, "Покупал сам, есть чек"),
        card("6", "iPhone 13 mini", 38000, "Только предоплата, пишите в WhatsApp"),
    ])
    res = await monitor.check(await repo.get_search(sid))
    assert res.new == 5 and res.sent == 1
    assert "Pro" in fake_session.sent("SendPhoto")[0]["caption"]
    skipped = await repo.skipped_items(sid)
    reasons = {i.item_id: i.skip_reason for i in skipped}
    assert reasons == {"2": "🧹 перевыложено", "3": "🧹 аксессуар/запчасть, а не сам товар",
                       "4": "🧹 «куплю» / выкуп / услуги", "6": "🧹 признаки мошенничества"}
    assert (await repo.get_search(sid)).junk_total == 4

    # тот же товар во втором отслеживании пользователя не придёт ещё раз
    url2 = "https://www.avito.ru/rossiya/telefony?q=iphone+13&s=104"
    s2 = await repo.create_search(1, "s2", url2, 300)
    fetcher.pages[url2] = search_page([])
    await monitor.check(await repo.get_search(s2.id))
    fake_session.clear()
    fetcher.pages[url2] = search_page([card("5", "iPhone 13 Pro", 52000, "Покупал сам, есть чек")])
    res = await monitor.check(await repo.get_search(s2.id))
    assert res.sent == 0 and res.skipped == {"🧹 уже присылал в другом поиске": 1}


async def test_search_override_and_site_profile(db, bot, fake_session, fetcher, cfg):
    # своё правило у отслеживания: фильтр выключен — приходит всё
    monitor, sid = await _monitor_setup(cfg, bot, fetcher, junk="[]")
    fetcher.pages[URL] = search_page([])
    await monitor.check(await repo.get_search(sid))
    fetcher.pages[URL] = search_page([card("3", "Чехол для iPhone 13", 900)])
    res = await monitor.check(await repo.get_search(sid))
    assert res.sent == 1

    # профиль Авито: общие стоп-слова, порог снижения цены, без звука
    user = await repo.get_user(1)
    raw = P.with_pref(user, "avito", "stop", "витрина")
    await repo.update_user(1, site_prefs=raw)
    user = await repo.get_user(1)
    await repo.update_user(1, site_prefs=P.with_pref(user, "avito", "silent", True))
    user = await repo.get_user(1)
    await repo.update_user(1, site_prefs=P.with_pref(user, "avito", "drop", 20))
    fake_session.clear()
    fetcher.pages[URL] = search_page([card("3", "Чехол для iPhone 13", 850),          # −5.5% — меньше порога
                                      card("7", "iPhone 13 витрина", 30000), card("8", "iPhone 13", 41000)])
    res = await monitor.check(await repo.get_search(sid))
    assert res.price_drops == 0 and res.skipped == {"стоп-слова": 1} and res.sent == 1
    assert fake_session.sent("SendPhoto")[0]["disable_notification"] is True
    # Дром о том же профиле ничего не знает
    assert P.site_prefs(await repo.get_user(1), "drom", cfg)["stop"] == ""


async def test_profile_screens_through_bot(env):  # noqa: F811
    send, s, fetcher, monitor, rt = env
    await send(msg_update("/settings"))
    assert any("Авито — мои настройки" in b["text"] for b in buttons(s.sent("SendMessage")[-1]))
    await send(cb_update("sp:drom:show:"))
    assert "Дром — <b>ваши настройки</b>" in s.texts()[-1] and "строгий" in s.texts()[-1]
    await send(cb_update("sp:drom:city:"))
    await send(cb_update("sp:drom:setcity:54"))       # Новосибирск
    await send(cb_update("sp:drom:age:"))
    await send(cb_update("jk:drom:lvl:base"))
    await send(cb_update("jk:drom:t:rhd"))
    p = P.site_prefs(await repo.get_user(1), "drom", rt.settings)
    assert p["city"] == 54 and set(p["junk"]) == J.preset("drom", "base") | {"rhd"}
    assert p["max_age"] != 48
    assert P.site_prefs(await repo.get_user(1), "avito", rt.settings)["junk"] == sorted(J.preset("avito", "strict"))

    # мастер подставляет регион из профиля — можно сразу «Далее»
    s.clear()
    await send(msg_update("/new"))
    await send(cb_update("wz:site:drom"))
    await send(msg_update("kia"))
    await send(cb_update("wz:model:any"))
    screen = s.texts()[-1]
    assert "Новосибирск" in screen and "Подставил из ваших настроек" in screen

    # своё значение фильтра для одного отслеживания: на экране подтверждения
    await send(cb_update("wz:next:"))   # → цена
    await send(cb_update("wz:price:0"))
    await send(cb_update("wz:next:"))   # год → авто
    await send(cb_update("wz:next:"))   # авто → подтверждение
    assert "как в профиле (свой набор)" in s.texts()[-1]
    await send(cb_update("wz:junk:"))   # → выключен
    await send(cb_update("wz:junk:"))   # → базовый
    url = "https://auto.drom.ru/region54/kia/"
    fetcher.pages[url] = drom_page([drom_card("50000001", "Kia Rio, 2017", 900_000, ["1.6 л", "бензин"])])
    await send(cb_update("wz:save:"))
    search = (await repo.list_searches(1))[0]
    assert search.url == url and json.loads(search.junk) == "base"      # уровень хранится именем: новые правила подключатся сами

    # экран фильтра в карточке отслеживания и «как в профиле»
    s.clear()
    await send(cb_update(f"jk:s{search.id}:show:"))
    assert "Фильтр шлака" in s.texts()[-1] and "базовый" in s.texts()[-1]
    await send(cb_update(f"jk:s{search.id}:inherit:"))
    assert (await repo.get_search(search.id)).junk == ""
    s.clear()
    await send(cb_update(f"se:skipped:{search.id}:0"))
    assert "ничего не отсеяно" in s.texts()[-1]


def test_no_false_positives_on_typical_private_ads():
    """Типичные фразы частников не должны считаться шлаком даже на строгом уровне."""
    av = J.JunkContext(site="avito", query="iphone 13", median=50000)
    for title, desc in [
        ("iPhone 13 + чехол и стекло в подарок", "Продаю свой, покупал в магазине М.Видео, есть чек"),
        ("iPhone 13 128 ГБ", "Брал в кредит, кредит закрыт. Возможен обмен на Android"),
        ("Apple iPhone13 128gb", "Гарантия до марта, всё работает"),
        ("Айфон 13 синий", "Отправлю Авито Доставкой"),
    ]:
        assert J.junk_reason(L(title, desc=desc), AV, av) == "", title
    assert J.junk_reason(L("Sony PlayStation 5 Slim"), AV, J.JunkContext(query="ps5")) == ""
    assert J.junk_reason(L("RTX3060 12gb Palit"), AV, J.JunkContext(query="rtx 3060")) == ""
    assert J.junk_reason(L("Кроссовки Nike Air Max"), AV, J.JunkContext(query="кросовки nike")) == ""   # опечатка
    assert J.junk_reason(L("iPhone 13 на запчасти"), AV, av) == "аксессуар/запчасть, а не сам товар"

    dr = J.JunkContext(site="drom", median=2_000_000)
    car = dict(site="drom", specs="2.5 л, бензин, АКПП, 90 тыс. км")
    for desc in ["Машина не битая, не крашеная. Вложений не требует.",
                 "Обслуживалась у официального дилера, вся история ТО.",
                 "Брал в кредит, кредит закрыт, ПТС оригинал.",
                 "Пишите в WhatsApp или звоните.",
                 "Машина из Японии, в РФ с 2018 года, один хозяин."]:
        assert J.junk_reason(L("Toyota Camry, 2018", 2_000_000, desc, **car), DR, dr) == "", desc
    assert J.junk_reason(L("Toyota Camry, 2018", 2_000_000, "Битая, требует ремонта", **car), DR, dr) == "битый / не на ходу"
    assert J.junk_reason(L("Toyota Camry, 2018", 2_000_000, "Автосалон «Мир авто», кредит от 4%", **car), DR, dr) \
        == "автосалон / кредит"


def test_car_filter_not_damaged_phrases():
    from avitobot.analysis.cars import car_facts
    assert not car_facts(L("Kia Rio, 2017", desc="Не битая, не крашеная, вложений не требует", site="drom")).damaged
    assert car_facts(L("Kia Rio, 2017", desc="Битая, не на ходу", site="drom")).damaged


async def test_relevance_guard_turns_rule_off_for_odd_queries(db, bot, fake_session, fetcher, cfg):
    url = "https://www.avito.ru/moskva/telefony?q=яблочный+смартфон&s=104"
    monitor, sid = await _monitor_setup(cfg, bot, fetcher, url=url)
    fetcher.pages[url] = search_page([card(str(i), f"iPhone {10 + i}", 30000 + i) for i in range(1, 7)])
    res = await monitor.check(await repo.get_search(sid))
    assert res.first_run and res.notes and "выключено" in res.notes[0]
    rules = P.parse_rules((await repo.get_search(sid)).junk)
    assert rules is not None and "relevance" not in rules and "scam" in rules
    # обычный запрос — правило остаётся
    monitor2, sid2 = await _monitor_setup(cfg, bot, fetcher)
    fetcher.pages[URL] = search_page([card(str(i), f"iPhone 13 {i}", 30000 + i) for i in range(10, 16)])
    res = await monitor2.check(await repo.get_search(sid2))
    assert not res.notes and (await repo.get_search(sid2)).junk == ""


def test_homes_are_judged_by_their_own_rules():
    """Название жилья пишет сам Авито: район только в адресе, а «требует ремонта» — не поломка."""
    def why(query, title, address="", description="Рядом метро.", price=6_000_000):
        l = Listing("1", title, "https://www.avito.ru/moskva/kvartiry/x_1", price, address=address, description=description, image_url="x")
        return J.junk_reason(l, J.preset("avito", "strict"), J.JunkContext(query=query))
    flat = "2-к. квартира, 58 м², 5/9 эт."
    assert not why("2-к. квартира", flat) and not why("2-к. квартира жулебино", flat, "Москва, р-н Жулебино, ул. Миля, 1")
    assert not why("1-к. квартира", "1-к. апартаменты, 38 м², 5/9 эт.") and not why("2-к. квартира", flat, description="Требует ремонта.")
    assert why("1-к. квартира", flat, "Москва, 1-я улица, 1", "1-й подъезд") and why("2-к. квартира жулебино", flat, "Москва, Арбат")
    assert why("iphone 13", "iPhone 13", description="Требует ремонта, разбит экран.", price=20_000)
