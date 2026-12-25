from datetime import datetime, timedelta

from avitobot.avito.parser import detect_block, parse_age, parse_item_page, parse_price, parse_search
from avitobot.avito.urls import (
    detect_category,
    extract_item_id,
    find_avito_url,
    is_item_url,
    is_search_url,
    normalize_search_url,
    suggest_search_name,
)

from .fixtures import BLOCK_PAGE, ITEM_PAGE, card, search_page


def test_normalize_search_url_forces_date_sort_and_drops_junk():
    url = "https://m.avito.ru/moskva/telefony?context=abc&utm_source=x&q=iphone&s=1&p=3"
    assert normalize_search_url(url) == "https://www.avito.ru/moskva/telefony?q=iphone&s=104"


def test_item_and_search_urls():
    item = "https://www.avito.ru/moskva/telefony/iphone_13_128gb_4012345678?context=xyz"
    assert extract_item_id(item) == "4012345678"
    assert is_item_url(item)
    assert not is_search_url(item)
    assert is_item_url("https://avito.ru/4012345678")
    assert is_search_url("https://www.avito.ru/moskva/telefony/mobilnye_telefony/apple-ASgBAgICAUSwwQ2OWg")
    assert not is_search_url("https://www.avito.ru/profile/items")
    assert not is_search_url("https://example.com/moskva")


def test_find_url_in_shared_text():
    text = "Смотри, что нашёл на Авито: iPhone 13 https://www.avito.ru/moskva/telefony/iphone_13_4012345678, круто?"
    assert find_avito_url(text) == "https://www.avito.ru/moskva/telefony/iphone_13_4012345678"
    assert find_avito_url("просто текст") is None


def test_category_and_name():
    assert detect_category("https://www.avito.ru/moskva/avtomobili/bmw") == "auto"
    assert detect_category("https://www.avito.ru/kazan/kvartiry/sdam/na_dlitelnyy_srok") == "realty"
    assert detect_category(None, "Продаю iPhone 12") == "phones"
    assert detect_category("https://www.avito.ru/moskva/sobaki") == "animals"
    assert detect_category(None, "Что-то непонятное") == "general"
    assert suggest_search_name("https://www.avito.ru/moskva?q=iphone+13&s=104") == "iphone 13 · Москва"
    assert "Москва" in suggest_search_name("https://www.avito.ru/moskva/telefony/mobilnye_telefony-ASgBAgICAUSwwQ2OWg")


def test_parse_search_cards():
    html = search_page(
        [card("1001", "iPhone 13, 128 ГБ", 45000, "Отличное состояние"),
         card("1002", "iPhone 12 &amp; чехол", None, date="3 дня назад")],
        extra=[card("9999", "iPhone из другого города", 30000)],
    )
    items = parse_search(html)
    assert [i.item_id for i in items] == ["1001", "1002"]  # блок «в других городах» пропущен
    first = items[0]
    assert first.title == "iPhone 13, 128 ГБ"
    assert first.price == 45000
    assert first.url == "https://www.avito.ru/moskva/telefony/iphone_1001"  # без context/slocation
    assert first.image_url.endswith("l_1001.jpg")  # самая большая картинка из srcset
    assert first.description == "Отличное состояние"
    assert first.address == "Москва, м. Сокол"
    assert first.date_text == "5 минут назад"
    assert items[1].price is None
    assert items[1].title == "iPhone 12 & чехол"


def test_parse_item_page():
    l = parse_item_page(ITEM_PAGE, "https://www.avito.ru/moskva/telefony/iphone_13_4012345678")
    assert l.item_id == "4012345678"
    assert l.title == "iPhone 13, 128 ГБ"
    assert l.price == 45000
    assert l.params == {"Производитель": "Apple", "Встроенная память": "128 ГБ"}
    assert "Есть коробка." in l.description and "\n" in l.description
    assert l.address.startswith("Москва")
    assert l.seller == "Иван" and l.seller_type == "Частное лицо" and l.seller_rating == "4,9"
    assert l.has_delivery
    assert l.date_text == "2 часа назад"
    assert l.is_full


def test_detect_block_and_price():
    assert detect_block(BLOCK_PAGE, 200)
    assert detect_block("<html>ok</html>", 429) == "HTTP 429"
    assert detect_block(search_page([card("1", "x", 1)]), 200) is None
    assert parse_price("45 000 ₽") == 45000
    assert parse_price("") is None


def test_parse_age():
    now = datetime(2026, 12, 8, 12, 0)
    assert parse_age("5 минут назад", now) == timedelta(minutes=5)
    assert parse_age("1 час назад", now) == timedelta(hours=1)
    assert parse_age("час назад", now) == timedelta(hours=1)
    assert parse_age("3 дня назад", now) == timedelta(days=3)
    assert parse_age("Только что", now) == timedelta(0)
    assert parse_age("Вчера в 14:00", now) == timedelta(days=1)
    assert parse_age("12 ноября", now) == timedelta(days=26, hours=12)
    assert parse_age("непонятно", now) is None


def test_one_broken_card_does_not_hide_the_others():
    broken = card("7", "iPhone 13 битый", 40000).replace("/moskva/telefony/iphone_7", "http://[::1/iphone_7")
    found = parse_search(search_page([card("1", "iPhone 13", 40000), broken, card("2", "iPhone 13 синий", 41000)]))
    assert [l.item_id for l in found] == ["1", "2"]
