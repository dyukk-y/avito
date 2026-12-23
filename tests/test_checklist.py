"""Чек-лист осмотра: какой список достаётся какому товару."""
from __future__ import annotations

import pytest

from avitobot.analysis.checklist import CAR_CHECKS, LISTS, find_vin, kind_of, steps_for
from avitobot.avito.parser import Listing


def ad(title, url="https://www.avito.ru/moskva/x_1", text="", **kw) -> Listing:
    return Listing("1", title, url, 1000, description=text, **kw)


@pytest.mark.parametrize("title,category,kind", [
    ("iPhone 13 128 ГБ", "phones", "phone"), ("Чехол для iPhone 13", "phones", "general"), ("MacBook Air M1", "general", "laptop"),
    ("Ноутбук Asus, RTX 3060", "general", "laptop"), ("Игровой ПК, RTX 3060", "general", "pc"), ("Видеокарта RTX 3080", "general", "gpu"),
    ("PlayStation 5 Slim", "general", "console"), ("Телевизор LG 55", "home", "tv"), ("Холодильник Bosch", "home", "tech"),
    ("Диван угловой", "home", "home"), ("Велосипед Stels", "sport", "bike"), ("Toyota Camry, 2019", "auto", "auto"),
    ("Мотоцикл Yamaha R6", "auto", "moto"), ("2-к. квартира, 54 м²", "realty", "realty"), ("Щенок корги", "animals", "animals"),
    ("Куртка зимняя", "clothes", "clothes"), ("Что-то странное", "general", "general")])
def test_kind(title, category, kind):
    assert kind_of(ad(title), category) == kind


def test_kind_by_address():
    assert kind_of(ad("Yamaha R6, 2010", "https://www.avito.ru/moskva/mototsikly_i_mototehnika/yamaha_1"), "auto") == "moto"
    assert kind_of(ad("Yamaha R6", site="drom"), "general") == "auto"


def test_lists_are_usable():
    for kind, steps in LISTS.items():
        keys = [s.key for s in steps]
        assert len(keys) == len(set(keys)) and 5 <= len(steps) <= 12, kind
        for s in steps:
            assert s.key.isalnum() and len(s.key) <= 12 and s.text and s.how and len(s.how) < 130, (kind, s)
    assert steps_for(ad("iPhone 13"), "phones")[-1].key == "pay" and all(u.startswith("https://") for _, u in CAR_CHECKS)


def test_vin():
    assert find_vin(ad("Camry", text="VIN: xw7bf4fk60s012345, обмен")) == "XW7BF4FK60S012345"
    assert not find_vin(ad("Camry", text="номер 12345678901234567 и ABCDEFGHJKLMNPRST")) and not find_vin(ad("Camry"))
