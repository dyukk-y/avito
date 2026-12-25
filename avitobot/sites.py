"""Площадки (Авито, Дром): единая точка для ссылок и парсеров."""
from __future__ import annotations

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .avito import parser as avito_parser
from .avito import urls as avito_urls
from .avito.parser import Listing
from .drom import parser as drom_parser
from .drom import urls as drom_urls

NAMES = {"avito": "Авито", "drom": "Дром"}
ICONS = {"avito": "🟢", "drom": "🚗"}


def find_url(text: str | None) -> str | None:
    """Первая ссылка на Авито или Дром в тексте."""
    if not text:
        return None
    candidates = [u for u in (avito_urls.find_avito_url(text), drom_urls.find_drom_url(text)) if u]
    if not candidates:
        return None
    return min(candidates, key=lambda u: text.find(u))


def site_of(url: str) -> str | None:
    if avito_urls.is_avito_url(url):
        return "avito"
    if drom_urls.is_drom_url(url):
        return "drom"
    return None


def classify(url: str) -> tuple[str | None, str | None]:
    """(площадка, «item» | «search» | None)."""
    site = site_of(url)
    if site == "avito":
        if avito_urls.is_item_url(url):
            return site, "item"
        return site, "search" if avito_urls.is_search_url(url) else None
    if site == "drom":
        if drom_urls.is_item_url(url):
            return site, "item"
        return site, "search" if drom_urls.is_search_url(url) else None
    return None, None


def normalize_search(site: str, url: str) -> str:
    return drom_urls.normalize_search_url(url) if site == "drom" else avito_urls.normalize_search_url(url)


def normalize_item(site: str, url: str) -> str:
    return drom_urls.normalize_item_url(url) if site == "drom" else avito_urls.normalize_item_url(url)


def page_url(site: str, url: str, page: int) -> str:
    """Следующие страницы выдачи: Авито — ?p=2, Дром — …/page2/."""
    if page <= 1:
        return url
    p = urlparse(url)
    if site == "drom":
        return urlunparse(p._replace(path=p.path.rstrip("/") + f"/page{page}/"))
    params = [(k, v) for k, v in parse_qsl(p.query) if k != "p"] + [("p", str(page))]
    return urlunparse(p._replace(query=urlencode(params)))


def item_id(site: str, url: str) -> str | None:
    return drom_urls.extract_item_id(url) if site == "drom" else avito_urls.extract_item_id(url)


def suggest_name(site: str, url: str) -> str:
    return drom_urls.suggest_name(url) if site == "drom" else avito_urls.suggest_search_name(url)


def parse_search(site: str, html: str) -> list[Listing]:
    return drom_parser.parse_search(html) if site == "drom" else avito_parser.parse_search(html)


def parse_item(site: str, html: str, url: str) -> Listing | None:
    return drom_parser.parse_item_page(html, url) if site == "drom" else avito_parser.parse_item_page(html, url)


# «Ничего не найдено» — сайт сам говорит, что выдача пустая (иначе это могла быть проверка на робота)
_EMPTY_RE = re.compile(r"ничего\s+не\s+найдено|не\s+найдено\s+ни\s+одного|объявлений\s+не\s+найдено|нет\s+объявлений|"
                       r"по\s+(?:вашему|данному)\s+запросу\s+(?:ничего|объявлений)|data-marker=\"empty|"
                       r"(?<!\d)(?<!\d\s)0\s+объявлений", re.I)


def says_empty(html: str) -> bool:
    return bool(_EMPTY_RE.search(avito_parser.slim(html)))        # в скриптах лежат все надписи сайта, в том числе ненужные сейчас


# Настоящая страница — мегабайты, и разбирать её полсекунды и дольше. Делаем это в стороне, чтобы бот тем временем отвечал
# на кнопки, и по одной: две разобранные страницы сразу на маленьком тарифе могут не поместиться в память.
_reader = ThreadPoolExecutor(1, thread_name_prefix="reader")


async def read_search(site: str, html: str) -> tuple[list[Listing], bool]:
    """(объявления, сайт сам сказал, что ничего не нашлось)."""
    def work() -> tuple[list[Listing], bool]:
        found = parse_search(site, html)
        return found, not found and says_empty(html)
    return await asyncio.get_running_loop().run_in_executor(_reader, work)


async def read_item(site: str, html: str, url: str) -> Listing | None:
    return await asyncio.get_running_loop().run_in_executor(_reader, parse_item, site, html, url)
