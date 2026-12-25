"""Язык слов, отрицания, рынок по похожим, оценка объявления."""
from datetime import timedelta

import pytest

from avitobot import geo, sites
from avitobot import prefs as P
from avitobot.analysis import junk as J
from avitobot.analysis.lang import affirmed, rx
from avitobot.analysis.market import Sample, market_for
from avitobot.analysis.score import score_listing
from avitobot.analysis.text import analyze
from avitobot.avito.parser import Listing
from avitobot.bot import quick
from avitobot.db.models import Search, User
from avitobot.money import parse_range, short_money
from avitobot.monitor.filters import parse_words, passes

from .fixtures import DROM_ITEM_PAGE, ITEM_PAGE


def L(title, price=45000, desc="", **kw):
    return Listing(kw.pop("item_id", "1"), title, "https://www.avito.ru/moskva/telefony/x_1", price, description=desc,
                   image_url=kw.pop("image_url", "https://i"), **kw)


@pytest.mark.parametrize(("text", "include", "exclude", "ok"), [
    ("iPhone13 256 ГБ", "iphone 13 + 256gb", "", True),
    ("iPhone 13 128 ГБ", "13 + 256, 14", "", False),
    ("iPhone 14 128 ГБ", "13 + 256, 14", "", True),
    ("Без сколов и царапин", "", "скол, царапины", True),
    ("Есть сколы на рамке", "", "скол", False),
    ("Витринный образец", "", "витрина", False),
    ("Корпус не разбит", "", "разбит", True),
    ("Битва титанов", "", "бит", True),                 # короткое слово — только целиком
    ("Продам телефон", '"про"', "", False),            # в кавычках — ровно это слово
    ("Айфон 13 про", "«про»", "", True),
    ("Не работает экран", "", "не работает", False),   # само стоп-слово — отрицание
    ("Копия 1:1", "", "1:1", False),
])
def test_word_language(text, include, exclude, ok):
    assert passes(L(text), None, None, parse_words(include), parse_words(exclude))[0] is ok


@pytest.mark.parametrize(("text", "yes"), [
    ("машина в залоге", True), ("не в залоге", False), ("залогов нет", False), ("Залог: нет", False),
    ("в залоге, торга нет", True), ("без залогов и ограничений", False), ("Арестов, штрафов, залогов нет.", False),
])
def test_negation(text, yes):
    assert bool(affirmed(rx(r"залог\w*"), text)) is yes


def test_flags_understand_negation():
    assert not analyze(L("iPhone 13", desc="Без предоплаты, в WhatsApp не общаюсь, не копия")).flags
    assert len(analyze(L("iPhone 13", desc="Нужна предоплата, пишите в WhatsApp")).flags) >= 2


def test_market_compares_only_similar():
    old = [Sample(f"iPhone 11 {g} ГБ", 20_000 + i * 200, f"a{i}") for i, g in enumerate([64, 128] * 6)]
    new = [Sample("iPhone 13 Pro 256 ГБ", 60_000 + i * 500, f"b{i}") for i in range(8)]
    m = market_for("iPhone 13 Pro, 256gb", old + new)
    assert m and m.similar and 60_000 <= m.stats.median <= 64_000
    assert market_for("iPhone 13 Pro 256 ГБ, 2 сим, код 4471", new).similar            # случайные числа не мешают
    assert market_for("iPhone 7 32 ГБ", old + new) is None            # похожих нет, выдача разношёрстная — молчим
    cars = [Sample(f"Toyota Camry, {y}", p, f"c{y}{i}") for y, p in ((2010, 900_000), (2020, 2_800_000)) for i in range(6)]
    assert market_for("Toyota Camry, 2020", cars, is_auto=True).stats.median == 2_800_000
    assert market_for("Toyota Camry, 2015", cars, is_auto=True) is None


def test_score_orders_good_above_bad():
    samples = [Sample("iPhone 13 128 ГБ", 45_000 + i * 300, f"s{i}") for i in range(10)]

    def score(l, age=None):
        return score_listing(l, analyze(l), market_for(l.title, samples), age)
    good = score(L("iPhone 13 128 ГБ", 37_000, "Состояние отличное, один владелец. " * 8, seller_type="Частное лицо",
                   seller_rating="4,9"), timedelta(minutes=5))
    plain = score(L("iPhone 13 128 ГБ", 46_000, "Продаю"))
    bad = score(L("iPhone 13 128 ГБ", 58_000, "Нужна предоплата, пишите в телеграм", image_url=None))
    assert good.value >= 80 > plain.value > bad.value and bad.value < 40
    assert any("дешевле похожих" in x for x in good.plus) and any("тревожные" in x for x in bad.minus)
    trap = score(L("iPhone 13 128 ГБ", 12_000, "Продаю"))
    assert trap.value < plain.value                                    # слишком дёшево — не «выгодно», а подозрительно


def test_item_pages_seller_and_closed():
    page = ITEM_PAGE.replace('<div data-marker="seller-info/name">Иван</div>',
                             '<div data-marker="seller-info/name"><a href="/user/abc123def456/profile?id=1">Иван</a></div>')
    url = "https://www.avito.ru/moskva/telefony/iphone_13_4012345678"
    l = sites.parse_item("avito", page, url)
    assert l.seller_id == "u:abc123def456" and l.seller_type == "Частное лицо" and not l.closed
    closed = sites.parse_item("avito", page.replace("<h1 ", "<div>Объявление снято с публикации</div><h1 ", 1), url)
    assert closed.closed
    # те же слова в описании продавца ничего не значат
    talk = sites.parse_item("avito", page.replace("Есть коробка.", "Если объявление снято с публикации — уже продано."), url)
    assert not talk.closed

    # «Автосалоны» и «Дилеры» в меню Дрома не делают частника салоном
    menu = DROM_ITEM_PAGE.replace("<h1>", "<nav><a>Автосалоны</a><a>Официальные дилеры</a></nav><h1>", 1)
    car = sites.parse_item("drom", menu, "https://moscow.drom.ru/toyota/camry/51234567.html")
    assert car.seller_type == "Частное лицо" and not car.closed


def test_junk_levels_pick_up_new_rules(cfg):
    """Список правил прошлой версии = её уровень: новые правила включаются сами, свои наборы не трогаем."""
    legacy = J.LEGACY_PRESETS["avito"]["strict"]
    assert P.resolve_rules("avito", sorted(legacy)) == J.preset("avito", "strict") > legacy
    own = legacy - {"shops"}
    assert P.resolve_rules("avito", sorted(own)) == own
    assert P.pack_rules("avito", J.preset("avito", "base")) == "base" and P.pack_rules("avito", {"scam"}) == ["scam"]
    s = Search(site="avito", url="https://www.avito.ru/all?q=iphone+13", junk='"off"', spec='{"query": "iphone 13", "exact": true}')
    assert P.search_rules(s, User(id=1, site_prefs=""), cfg) == {"variant"}
    ctx = J.JunkContext(query="iphone 13")
    assert J.junk_rule(L("iPhone 13 Pro Max"), {"variant"}, ctx) == "variant"
    assert J.junk_rule(L("iPhone 13, 128 ГБ"), {"variant"}, ctx) == ""


def test_page_urls():
    assert sites.page_url("avito", "https://www.avito.ru/moskva?q=ps5&s=104", 2) == "https://www.avito.ru/moskva?q=ps5&s=104&p=2"
    assert sites.page_url("drom", "https://auto.drom.ru/region77/toyota/?maxprice=5", 3) \
        == "https://auto.drom.ru/region77/toyota/page3/?maxprice=5"


# ------------------------------------------------------------------ ⚡ фраза → отслеживание

@pytest.mark.parametrize(("text", "expected"), [
    ("айфон 13 про до 50к москва", {"site": "avito", "query": "айфон 13 про", "city": "moskva", "pmax": 50_000, "cat": "telefony"}),
    ("iPhone 13 Pro 256 до 60 000 в Казани", {"query": "iPhone 13 Pro 256", "city": "kazan", "pmin": None, "pmax": 60_000}),
    ("ps5 от 20 до 40к", {"query": "ps5", "pmin": 20_000, "pmax": 40_000}),
    ("видеокарта rtx 3060 20000-28000", {"query": "видеокарта rtx 3060", "pmin": 20_000, "pmax": 28_000}),
    ("коляска 2 в 1 до 15к", {"query": "коляска 2 в 1", "pmax": 15_000}),
    ("куртка 48-50 до 5к", {"query": "куртка 48-50", "pmax": 5_000}),
    ("найди мне гитару yamaha до 30к питер от частников",
     {"query": "гитару yamaha", "city": "sankt-peterburg", "pmax": 30_000, "private": True}),
    ("коврики для камри", {"site": "avito", "query": "коврики для камри"}),
    ("camry от 2018 до 2 млн новосиб", {"site": "drom", "brand": "toyota", "model": "camry", "region": 54, "pmax": 2_000_000,
                                        "car": {"year_min": 2018}}),
    ("тойота камри 2015-2020 автомат полный привод пробег до 100к владивосток",
     {"brand": "toyota", "model": "camry", "region": 25,
      "car": {"year_min": 2015, "year_max": 2020, "gearbox": ["auto"], "drive": ["4wd"], "mileage_max": 100_000}}),
    ("Лада Веста 2019 года до 900 тыс екб не битая",
     {"brand": "lada", "model": "vesta", "region": 66, "pmax": 900_000,
      "car": {"year_min": 2019, "year_max": 2019, "no_damaged": True}}),
    ("кия рио до 1.2 млн на авито казань", {"site": "avito", "cat": "avtomobili", "query": "Kia Rio", "city": "kazan",
                                            "pmax": 1_200_000}),
    ("ваз 2107 до 100000", {"brand": "lada", "model": "2107", "pmin": None, "pmax": 100_000}),
    ("айфон 13 про макс 256 до 60к", {"query": "айфон 13 про макс 256", "pmax": 60_000}),
    ("айфон 13 максимум 50000", {"query": "айфон 13", "pmax": 50_000}),
    ("солярис 2017 до 800 тысяч", {"model": "solaris", "pmax": 800_000, "car": {"year_min": 2017, "year_max": 2017}, "_tail": ""}),
    ("электромобиль nissan leaf до 1.5 млн", {"brand": "nissan", "model": "leaf", "car": {"fuel": ["electro"]}}),
    ("bmw 520 до 1 млн", {"brand": "bmw", "model": "5-series", "_tail": "520"}),
    ("бмв е39", {"brand": "bmw", "model": "5-series", "_tail": "е39"}),
    ("мерседес е200", {"brand": "mercedes-benz", "model": "e-class"}),
    ("мерседес с180 на авито", {"site": "avito", "query": "Mercedes-Benz C-класс"}),
    ("тесла модель y", {"site": "avito"}), ("tesla model y", {"site": "drom", "brand": "tesla", "model": "model_y"}),
    ("джип тойота", {"site": "drom", "brand": "toyota", "model": "", "_tail": "джип"}),
    ("кроссовер до 2 млн", {"site": "drom", "pmax": 2_000_000}),
    ("солярис до 900 механика", {"model": "solaris", "pmax": 900_000}), ("volvo xc90 до 2.5", {"model": "xc90", "pmax": 2_500_000}),
    ("skoda octavia a7 1.8", {"model": "octavia", "_tail": "a7 1.8", "pmax": None}),
    ("macbook air m2 до 80 тыщ", {"query": "macbook air m2", "pmax": 80_000}),
    # «машина», «автомат», «робот», «дизельный» — не только про автомобили
    ("робот пылесос xiaomi до 15к", {"site": "avito", "query": "робот пылесос xiaomi", "cat": "bytovaya_tehnika", "pmax": 15_000}),
    ("стиральная машина автомат lg до 15к", {"site": "avito", "query": "стиральная машина автомат lg", "cat": "bytovaya_tehnika"}),
    ("генератор дизельный", {"site": "avito", "query": "генератор дизельный"}),
    ("прицеп для авто", {"site": "avito", "query": "прицеп для авто"}),
    ("машина на пульте", {"site": "avito", "query": "машина на пульте"}),
    ("шкаф купе", {"site": "avito", "query": "шкаф купе", "cat": "mebel_i_interer"}),
    # суммы словами и по частям
    ("nissan x-trail 2015г до 1 млн 300 тыс", {"model": "x-trail", "pmax": 1_300_000}),
    ("камри до 1 млн 300", {"model": "camry", "pmax": 1_300_000}),
    ("айфон 11 до десяти тысяч", {"query": "айфон 11", "pmax": 10_000}), ("лада гранта до миллиона", {"pmax": 1_000_000}),
    ("авто до полумиллиона", {"pmax": 500_000}), ("bmw до полутора миллионов", {"brand": "bmw", "pmax": 1_500_000}),
    ("xbox series x меньше 35 тысяч", {"query": "xbox series x", "pmax": 35_000}),
    ("ps5 не меньше 30к не больше 45к", {"query": "ps5", "pmin": 30_000, "pmax": 45_000}),
    ("коляска три в одном до 20к", {"query": "коляска три в одном", "pmax": 20_000}),
    # размеры — не цена
    ("ноутбук оперативка от 16 гб до 60к", {"query": "ноутбук оперативка от 16 гб", "pmin": None, "pmax": 60_000}),
    ("монитор от 27 дюймов до 20 тысяч", {"query": "монитор от 27 дюймов", "pmin": None, "pmax": 20_000}),
    # города-спутники
    ("электросамокат xiaomi pro 2 подольск до 15к", {"query": "электросамокат xiaomi pro 2", "city": "podolsk"}),
    ("солярис мытищи до 900", {"model": "solaris", "region": 50}), ("диван в королёве", {"query": "диван", "city": "korolev"}),
    ("шахматы королева", {"query": "шахматы королева", "city": None}), ("дом в раменском", {"query": "дом", "city": "ramenskoe"}),
    ("швейная машинка подольск 142", {"query": "швейная машинка подольск 142", "city": None}),
    # квартиры: на сайте они называются «1-к. квартира, 38 м²», а аренда от продажи отличается ценой
    ("сниму однушку в москве до 50 тысяч", {"query": "1-к. квартира", "cat": "kvartiry", "city": "moskva", "pmin": None, "pmax": 50_000}),
    ("куплю 2-комнатную квартиру казань до 7 млн", {"query": "2-к. квартира", "pmin": 700_000, "pmax": 7_000_000}),
    ("трёшка от 5 до 8 млн", {"query": "3-к. квартира", "pmin": 5_000_000, "pmax": 8_000_000}),
    ("снять студию питер", {"query": "квартира-студия", "cat": "kvartiry", "pmax": 300_000}),
    ("сниму квартиру краснодар", {"query": "", "cat": "kvartiry", "city": "krasnodar"}),
    ("палатка двухкомнатная", {"query": "палатка двухкомнатная", "cat": ""}), ("студия звукозаписи", {"query": "студия звукозаписи"}),
    ("квартирный звонок", {"query": "квартирный звонок", "cat": ""}),
    ("посуточно квартира сочи", {"query": "", "cat": "kvartiry", "city": "sochi"}),
    ("2 к кв жулебино до 12 млн", {"query": "2-к. квартира жулебино", "pmax": 12_000_000}),
    ("сниму дом истра до 80к", {"query": "дом", "cat": "doma_dachi_kottedzhi", "city": "istra", "pmin": None, "pmax": 80_000}),
    ("дача в дмитрове до 3 млн", {"query": "дача", "cat": "doma_dachi_kottedzhi", "pmin": 300_000}),
    ("сниму комнату в питере", {"query": "комната", "city": "sankt-peterburg", "pmax": 300_000}),
    ("кукольный дом до 5к", {"query": "кукольный дом", "cat": ""}), ("дом на колесах до 3 млн", {"query": "дом на колесах", "cat": ""}),
    # модель без марки — машина, если рядом только цена, год и коробка
    ("нива до 500", {"site": "drom", "brand": "lada", "model": "niva", "pmax": 500_000}), ("куплю ниву до 300", {"model": "niva"}),
    ("веста 2019 автомат", {"brand": "lada", "model": "vesta"}), ("х5 до 3 млн", {"brand": "bmw", "model": "x5"}),
    ("калина саженцы", {"site": "avito", "query": "калина саженцы"}), ("rx 580 до 10к", {"site": "avito", "query": "rx 580"}),
    ("а4 бумага до 500", {"site": "avito", "query": "а4 бумага", "pmax": 500}), ("golf до 3к", {"site": "avito", "query": "golf"}),
    # год словами
    ("камри выше 2018", {"car": {"year_min": 2018}}), ("камри не выше 2018", {"car": {"year_max": 2018}}),
    ("камри не новее 2015", {"car": {"year_max": 2015}}), ("камри старше 2010", {"car": {"year_max": 2010}, "_tail": ""}),
    ("камри до 2015", {"car": {"year_max": 2015}, "pmax": None}), ("камри до 2000", {"pmax": 2_000_000}),
    # дорогие вещи не стоят 20 рублей
    ("айфон меньше 20", {"query": "айфон", "pmax": 20_000}), ("ps5 от 20 до 40", {"pmin": 20_000, "pmax": 40_000}),
    ("айфон до 20 руб", {"pmax": 20}), ("чехол на айфон до 100", {"query": "чехол на айфон", "pmax": 100}),
    # числа и слова, похожие на цену, но не цена
    ("рубашка поло до 2к", {"query": "рубашка поло", "pmax": 2000}), ("рубанок до 3 тысяч", {"query": "рубанок", "pmax": 3000}),
    ("зарядка 65 вт", {"query": "зарядка 65 вт", "pmax": None}), ("запчасти 2110", {"query": "запчасти 2110", "pmax": None}),
    ("замок 50 мм", {"query": "замок 50 мм", "pmax": None}), ("набор за 1 клик", {"query": "набор за 1 клик", "pmax": None}),
    ("4к телевизор", {"query": "4к телевизор", "pmax": None}),
    ("монитор 2к 27 дюймов до 20к", {"query": "монитор 2к 27 дюймов", "pmax": 20_000}),
    ("платье от 42 до 46 до 3к", {"query": "платье от 42 до 46", "pmin": None, "pmax": 3000}),
    ("автокресло от 9 до 36 кг до 10к", {"query": "автокресло от 9 до 36 кг", "pmin": None, "pmax": 10_000}),
    ("набор ключей от 8 до 32", {"query": "набор ключей от 8 до 32", "pmax": None}),
    ("монета 10 рублей 2012", {"query": "монета 10 рублей 2012", "pmax": None}), ("монета до 500 рублей", {"query": "монета", "pmax": 500}),
])
def test_quick_phrase(text, expected):
    d = quick.parse(text)
    assert {k: d.get(k) for k in expected} == expected


def test_search_for_rent_keeps_rent_offers():
    from avitobot.db.models import Search
    from avitobot.monitor.judge import _for_rent
    home = "https://www.avito.ru/moskva/doma_dachi_kottedzhi?q=дом"
    assert _for_rent(Search(url=home, max_price=80_000)) and _for_rent(Search(url="https://www.avito.ru/moskva/kvartiry/sdam"))
    assert not _for_rent(Search(url=home, max_price=6_000_000)) and not _for_rent(Search(url=home))
    assert not _for_rent(Search(url="https://www.avito.ru/moskva/telefony?q=iphone", max_price=50_000))


def test_quick_ignores_small_talk_and_swaps_sites():
    assert quick.parse("привет")["_signals"] == [] and quick.parse("как дела")["_signals"] == []
    assert quick.parse("до 50к") is None
    drom = quick.parse("бмв х5 от 2016 до 3 млн красноярск")
    avito = quick.to_avito(drom)
    assert avito["query"] == "BMW X5" and avito["city"] == "krasnoyarsk" and avito["car"] == {"year_min": 2016}
    back = quick.to_drom(avito)
    assert (back["brand"], back["model"], back["region"]) == ("bmw", "x5", 24)


@pytest.mark.parametrize(("text", "slug", "region"), [
    ("Красноярск", "krasnoyarsk", 24), ("краснодар", "krasnodar", 23), ("в Нижнем Новгороде", "nizhniy_novgorod", 52),
    ("нижний тагил", "nizhniy_tagil", 66), ("ростов", "rostov-na-donu", 61), ("подмосковье", "moskovskaya_oblast", 50),
    ("в твери", "tver", 69), ("вся россия", "all", 0),
])
def test_cities(text, slug, region):
    c = geo.find_city(text)
    assert (c.slug, c.region) == (slug, region)


def test_city_is_not_seen_in_ordinary_words():
    for text in ("диван от владимира", "нижний ящик комода", "ростовая кукла", "велосипед stels"):
        assert geo.find_city(text) is None


# ------------------------------------------------------------------ 💰 цена словами

@pytest.mark.parametrize(("text", "expected"), [
    ("до 50 000 р", (None, 50_000)), ("50 тысяч", (None, 50_000)), ("до 50000 рублей", (None, 50_000)), ("до 900 тыс.", (None, 900_000)),
    ("40-50к", (40_000, 50_000)), ("от 40 до 50к", (40_000, 50_000)), ("5000 — 9000", (5_000, 9_000)),
    ("50 000 - 70 000 ₽", (50_000, 70_000)),
    ("1.2-1.5 млн", (1_200_000, 1_500_000)), ("до 1,5 млн", (None, 1_500_000)), ("до миллиона", (None, 1_000_000)),
    ("полтора миллиона", (None, 1_500_000)), ("5.000", (None, 5_000)), ("1.250 млн", (None, 1_250_000)), ("до 900т", (None, 900_000)),
    ("от 10 тыс", (10_000, None)), ("не дороже 5000", (None, 5_000)), ("цена до 30к", (None, 30_000)),
    ("нет", (None, None)), ("0", (None, None)),
])
def test_price_in_words(text, expected):
    assert parse_range(text) == expected


@pytest.mark.parametrize("text", ["дорого", "до", "iphone 13", "2 яблока", "", "99999999999999"])
def test_unclear_price_is_an_error(text):
    with pytest.raises(ValueError):
        parse_range(text)


@pytest.mark.parametrize(("text", "expected"), [
    ("до 900", (None, 900_000)), ("до 2.5", (None, 2_500_000)), ("1-2,5", (1_000_000, 2_500_000)), ("500-900", (500_000, 900_000)),
    ("от 1.5 до 2 млн", (1_500_000, 2_000_000)), ("800-1200", (800_000, 1_200_000)), ("150000", (None, 150_000)), ("900 руб", (None, 900)),
])
def test_car_price_without_unit(text, expected):
    assert parse_range(text, car=True) == expected


def test_short_money_keeps_the_meaning():
    assert [short_money(v) for v in (999, 1500, 45_000, 1_250_000, 2_000_000, 150_000_000)] \
        == ["999", "1.5 тыс", "45 тыс", "1.25 млн", "2 млн", "150 млн"]
