import pytest

from avitobot import sites
from avitobot.analysis.cars import car_facts, facts_line, passes_car_filters
from avitobot.analysis.questions import build_questions
from avitobot.analysis.text import analyze
from avitobot.avito.parser import Listing
from avitobot.drom import urls as dr
from avitobot.drom.parser import parse_item_page, parse_search

from .fixtures import DROM_ITEM_PAGE, drom_card, drom_page


def test_drom_urls():
    assert dr.build_search_url("toyota", "camry", 77, None, 2_000_000, 2015) == \
        "https://auto.drom.ru/region77/toyota/camry/?maxprice=2000000&minyear=2015"
    assert dr.build_search_url() == "https://auto.drom.ru/all/"
    item = "https://moscow.drom.ru/toyota/camry/54123456.html"
    assert dr.extract_item_id(item) == "d54123456"
    assert sites.classify(item) == ("drom", "item")
    assert sites.classify("https://auto.drom.ru/region77/toyota/camry/?maxprice=2000000") == ("drom", "search")
    assert sites.classify("https://moscow.drom.ru/auto/toyota/") == ("drom", "search")
    assert sites.classify("https://www.avito.ru/moskva/telefony") == ("avito", "search")
    assert dr.find_brand("тойота") == "toyota" and dr.find_brand("Mercedes") == "mercedes-benz"
    assert dr.find_brand("Land Rover") == "land_rover"
    assert dr.slugify("Land Cruiser Prado") == "land_cruiser_prado"
    assert dr.slugify("Веста") == "vesta"
    assert dr.suggest_name("https://auto.drom.ru/region77/toyota/camry/?maxprice=2000000") == \
        "Toyota Camry · до 2 млн · Москва"
    text = "смотри https://auto.drom.ru/region54/lada/vesta/ и всё"
    assert sites.find_url(text) == "https://auto.drom.ru/region54/lada/vesta/"


def test_parse_drom_search():
    html = drom_page([
        drom_card("54123456", "Toyota Camry, 2018", 2_150_000, ["2.5 л (181 л.с.)", "бензин", "АКПП", "передний", "92 тыс. км"]),
        drom_card("54123457", "Toyota Camry, 2012", 1_100_000, ["2.4 л", "бензин", "МКПП", "передний", "210 тыс. км"]),
    ])
    items = parse_search(html)
    assert [i.item_id for i in items] == ["d54123456", "d54123457"]
    first = items[0]
    assert first.site == "drom" and first.title == "Toyota Camry, 2018" and first.price == 2_150_000
    assert first.url == "https://moscow.drom.ru/toyota/camry/54123456.html"
    assert "АКПП" in first.specs and "92 тыс. км" in first.specs
    assert first.address == "Москва" and first.date_text == "10 минут назад"
    assert first.image_url.endswith("54123456.jpg")
    f = car_facts(first)
    assert (f.year, f.mileage, f.gearbox, f.fuel, f.drive) == (2018, 92_000, "auto", "petrol", "front")
    assert facts_line(f) == "2018 г., 92 000 км, акпп, бензин, передний"


def test_parse_drom_item():
    l = parse_item_page(DROM_ITEM_PAGE, "https://moscow.drom.ru/toyota/camry/54123456.html")
    assert l.item_id == "d54123456"
    assert l.title == "Toyota Camry, 2019"
    assert l.price == 2_450_000
    assert l.params["Коробка передач"] == "АКПП" and "Город" not in l.params
    assert l.address == "Москва"
    assert "Один владелец" in l.description
    assert l.image_url == "https://s.auto.drom.ru/photo/big.jpg"
    assert l.seller_type == "Частное лицо"
    a = analyze(l)
    assert a.category == "auto"
    assert a.says("mileage") and a.says("accidents") and a.says("owners")
    prepared, mask = build_questions(l, a)
    keys = [p.key for p in prepared]
    assert "pts" in keys and "legal" in keys
    assert "condition" not in keys and "delivery" not in keys


def test_car_filters():
    def car(title, specs, desc=""):
        return Listing("d1", title, "https://auto.drom.ru/x/1.html", 1, description=desc, site="drom", specs=specs)
    camry = car("Toyota Camry, 2018", "2.5 л, бензин, АКПП, передний, 92 тыс. км")
    assert passes_car_filters(camry, {"year_min": 2015, "mileage_max": 100_000, "gearbox": ["auto", "cvt"]})[0]
    assert passes_car_filters(camry, {"year_min": 2019}) == (False, "год выпуска")
    assert passes_car_filters(camry, {"mileage_max": 50_000}) == (False, "пробег")
    assert passes_car_filters(camry, {"gearbox": ["manual"]}) == (False, "коробка")
    assert passes_car_filters(camry, {"drive": ["4wd"]}) == (False, "привод")
    broken = car("Lada Vesta, 2020", "1.6 л, бензин, МКПП", "Битая, после ДТП")
    assert passes_car_filters(broken, {"no_damaged": True}) == (False, "битый/не на ходу")
    # Авито: характеристики в названии
    avito = Listing("1", "Kia Rio 1.6 AT, 2017, 120 000 км", "https://www.avito.ru/x_123", 1)
    f = car_facts(avito)
    assert (f.year, f.mileage, f.gearbox) == (2017, 120_000, "auto")


@pytest.mark.parametrize(("text", "price"), [
    ("Camry 2015 450 000 ₽", 450_000), ("Camry, 2015 2 450 000 ₽ торг", 2_450_000), ("Camry 1200000 ₽", 1_200_000), ("Camry 2015", None)])
def test_price_without_price_tag(text, price):
    """Разметка цены пропала: берём её из текста, а год к ней не приклеиваем."""
    from bs4 import BeautifulSoup
    page = BeautifulSoup(drom_page([drom_card("54123456", "Toyota Camry, 2015", 1, ["2.5 л"])]), "lxml")
    page.select_one('[data-ftid="bull_price"]').decompose()
    page.select_one('[data-ftid="bull_location"]').string = text
    assert parse_search(str(page))[0].price == price
    assert parse_item_page(f"<h1>Toyota Camry</h1><p>{text}</p>", "https://moscow.drom.ru/toyota/camry/54123456.html").price == price
