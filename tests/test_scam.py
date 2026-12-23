"""Проверка сообщений продавца на обман: правила, чат и приложение."""
from __future__ import annotations

import time

import pytest

from avitobot.analysis.scam import fake_link, inspect, links

from .scam_corpus import BAD, GOOD, MISSED


def test_scam_is_seen_and_honest_people_are_left_alone():
    assert [t for t in BAD if inspect(t).level == "calm"] == []
    assert [t for t in GOOD if inspect(t).level != "calm"] == []
    assert len(MISSED) < len(BAD) / 10


@pytest.mark.parametrize("piece", ["x", "x.", "1 ", "код ", "http://", "a.b@", "а-", "оплатить сейчас "])
def test_long_nonsense_does_not_hang_the_bot(piece):
    started = time.perf_counter()
    inspect(piece * 5000)
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize("url,kind", [
    ("https://www.avito.ru/moskva/telefony/iphone_123456789", "official"), ("https://auto.drom.ru/moscow/toyota/camry/1.html", "official"),
    ("https://avito-dostavka.ru/order/1", "fake"), ("https://www.avito.ru.pay-order.site/item", "fake"), ("avlto.ru/pay", "fake"),
    ("https://авито-доставка.рф/1", "fake"), ("https://" + "авито-доставка.рф".encode("idna").decode(), "fake"),
    ("https://avito.ru@evil.site/avito", "fake"),
    ("clck.ru/abc", "short"), ("https://t.me/someone", "messenger"), ("https://www.cdek.ru/ru/tracking", "other"),
])
def test_links(url, kind):
    found = links(f"смотрите {url}, там всё")
    assert [k for _, k in found] == [kind]


def test_fake_link_only_for_our_sites():
    assert fake_link("вот https://avito-dostavka.ru/order") == "avito-dostavka.ru"
    assert not fake_link("https://www.avito.ru/moskva/x_1") and not fake_link("iphone 13 до 50к") and not fake_link("https://ya.ru")


def test_report_is_honest_about_limits():
    calm = inspect("Да, продаю")
    assert calm.level == "calm" and "не гарантия" in calm.advice and not calm.found
    assert inspect("").level == "calm"
    assert inspect("назовите код из смс").level == "danger"
