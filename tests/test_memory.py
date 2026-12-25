"""Настоящая страница весит мегабайты: бот не должен их копить, а на время разбора — замолкать."""
from __future__ import annotations

import asyncio
import dataclasses
import gc
import time
import weakref

import pytest
from bs4 import BeautifulSoup

from avitobot import sites
from avitobot.avito import parser
from avitobot.avito.fetcher import Fetcher, FetchResult
from avitobot.avito.parser import clean_text, parse_item_page, parse_search, slim
from avitobot.drom import parser as drom

from .fixtures import ITEM_PAGE, card, search_page

URL = "https://www.avito.ru/moskva/telefony?q=iphone&d="
FILLER = "<script>window.__x = '" + "данные " * 30_000 + "'</script>"


@pytest.fixture
def web(monkeypatch):
    f = Fetcher([], mode="http", request_gap=0)
    asked = []

    async def fetch(url, proxy):
        asked.append(url)
        return FetchResult(search_page([card("1", "iPhone 13", 40000)]) + "x" * 1_000_000 + url, 200, "http")
    monkeypatch.setattr(f.http, "fetch", fetch)
    f.asked = asked
    return f


async def test_pages_do_not_pile_up(web):
    web.cache_room = 3_500_000
    for i in range(8):
        await web.get(f"{URL}{i}")
    assert len(web._cache) == 3 and sum(len(p) for _, p in web._cache.values()) <= web.cache_room
    await web.get(f"{URL}7")
    assert len(web.asked) == 8                                    # последние — под рукой
    await web.get(f"{URL}0")
    assert len(web.asked) == 9


async def test_huge_page_is_still_remembered(web):
    web.cache_room = 10                                           # одна страница больше всего запаса
    await web.get(f"{URL}1")
    await web.get(f"{URL}1")
    assert len(web.asked) == 1 and len(web._cache) == 1


async def test_old_pages_are_thrown_away(web):
    for i in range(4):
        await web.get(f"{URL}{i}")
    for key, (at, page) in list(web._cache.items()):
        web._cache[key] = (at - web.cache_ttl - 1, page)
    await web.get(f"{URL}9")
    assert list(web._cache) == [f"{URL}9"]


# --------------------------------------------------------------- лёгкая копия страницы

def test_slim_keeps_what_we_read():
    page = ("<p>до</p><script>var a = '<div>';</script><SCRIPT type='application/ld+json'>{\"a\": 1}</SCRIPT>"
            "<style>p{}</style><svg><path d='M0'/></svg><p>после</p>")
    out = slim(page)
    assert "до" in out and "после" in out and '{"a": 1}' in out
    assert "var a" not in out and "p{}" not in out and "M0" not in out


@pytest.mark.parametrize("tail", ["<script>", "<svg>", "<style>", "<script", "</script>", "<svg><svg>"])
def test_slim_is_quick_on_broken_pages(tail):
    start = time.perf_counter()
    out = slim("<p>текст</p>" + tail * 60_000)
    assert "текст" in out and time.perf_counter() - start < 2


@pytest.mark.parametrize("tail", ["<script>", "<script", "<script type='application/json'>{", "1 ", "1", "2 000 ",
                                  "window.__initialData__ = \""])
@pytest.mark.parametrize("read", [parse_search, drom.parse_search, lambda p: parse_item_page(p, "https://www.avito.ru/x/iphone_1"),
                                  lambda p: drom.parse_item_page(p, "https://moscow.drom.ru/toyota/camry/54123456.html")])
def test_broken_page_does_not_stick(tail, read):
    start = time.perf_counter()
    read("<html><body><h1>Toyota</h1><p>" + tail * (200_000 // len(tail)) + "</p></body></html>")
    assert time.perf_counter() - start < 3


def test_answer_is_the_same_without_scripts():
    page = search_page([card(str(i), f"iPhone 13 №{i}", 40000 + i) for i in range(1, 6)])
    assert parse_search(page.replace("<body>", "<body>" + FILLER)) == parse_search(page)
    heavy = ITEM_PAGE.replace("<h1 ", FILLER + "<h1 ", 1)
    assert parse_item_page(heavy, "https://www.avito.ru/x/iphone_1") == parse_item_page(ITEM_PAGE, "https://www.avito.ru/x/iphone_1")


@pytest.mark.parametrize("read", [
    lambda: parse_search(search_page([card(str(i), f"iPhone 13 {i}", 40000) for i in range(1, 6)])),
    lambda: [parse_item_page(ITEM_PAGE, "https://www.avito.ru/x/iphone_1")]])
def test_page_is_not_kept_after_reading(monkeypatch, read):
    """Строка, вырезанная из дерева «как есть», держала бы в памяти всю страницу."""
    trees = []

    class Soup(BeautifulSoup):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            trees.append([weakref.ref(t) for t in self.find_all(True)])
    monkeypatch.setattr(parser, "BeautifulSoup", Soup)
    gc.collect()
    gc.disable()
    try:
        found = read()
        assert found and trees[0] and not [r for r in trees[0] if r() is not None]
    finally:
        gc.enable()
    for x in found:
        for f in dataclasses.fields(x):
            value = getattr(x, f.name)
            for v in value if isinstance(value, (list, tuple)) else [value]:
                assert not isinstance(v, str) or type(v) is str, f.name


async def test_bot_answers_while_page_is_read(monkeypatch):
    def slow(html):
        time.sleep(0.4)
        return []
    monkeypatch.setattr(sites.avito_parser, "parse_search", slow)
    monkeypatch.setattr(sites.drom_parser, "parse_search", slow)
    work = asyncio.gather(sites.read_search("avito", "<p>"), sites.read_search("drom", "<p>"))
    longest = 0.0
    while not work.done():
        t = time.perf_counter()
        await asyncio.sleep(0.005)
        longest = max(longest, time.perf_counter() - t)
    assert longest < 0.2 and await work == [([], False), ([], False)]


def test_signs_stay_what_they_were():
    assert clean_text("Лот №25, 45 м², ½ цены") == "Лот №25, 45 м², ½ цены"
    assert clean_text("5\u00a0000\u202f₽ 𝐢𝐏𝐡𝐨𝐧𝐞 ａｂｃ") == "5 000 ₽ iPhone abc"
