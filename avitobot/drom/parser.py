"""Разбор HTML Дрома: выдача (auto.drom.ru) и страница объявления.

Дром размечает элементы атрибутами data-ftid — они стабильнее, чем CSS-классы.
Для каждого поля есть запасные способы найти его.
"""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup, Tag

from ..avito.parser import (
    CLOSED_RE,
    Listing,
    clean_multiline,
    clean_text,
    parse_age,
    parse_price,
    photo_urls,
    read_each,
    seller_id_from,
    soup_of,
    text_without,
)
from .urls import extract_item_id, normalize_item_url

_PRICE_RE = re.compile(r"(?<!\d)(\d{1,3}(?:\s\d{3})+|\d{4,9})\s*₽")
_HREF_RE = re.compile(r"drom\.ru/.*?/\d{6,12}\.html|^/.*?/\d{6,12}\.html")


def _txt(tag: Tag | None) -> str:
    return clean_text(tag.get_text(" ", strip=True)) if tag else ""


def _image(card: Tag) -> str | None:
    img = card.find("img")
    if not img:
        return None
    srcset = img.get("srcset") or img.get("data-srcset") or ""
    if srcset:
        last = srcset.split(",")[-1].strip().split(" ")[0]
        if last.startswith("http"):
            return last
    for attr in ("src", "data-src"):
        val = img.get(attr) or ""
        if val.startswith("//"):
            val = "https:" + val
        if val.startswith("http"):
            return val
    return None


def _card_link(card: Tag) -> str:
    if card.name == "a" and card.get("href"):
        return card["href"]
    a = card.select_one('a[data-ftid="bull_title"]') or card.find("a", href=_HREF_RE)
    return a.get("href", "") if a else ""


def parse_search(html: str | None) -> list[Listing]:
    if not html:
        return []
    with soup_of(html) as soup:
        return _read_search(soup)


def _read_search(soup: BeautifulSoup) -> list[Listing]:
    cards = soup.select('[data-ftid="bulls-list_bull"]')
    if not cards:  # запасной вариант: каждая ссылка на объявление с заголовком
        cards = [a for a in soup.find_all("a", href=_HREF_RE) if a.find(["h3", "span", "div"])]
    out: list[Listing] = []
    seen: set[str] = set()
    for listing in read_each(cards, _parse_card):
        if listing.item_id not in seen:
            seen.add(listing.item_id)
            out.append(listing)
    return out


def _parse_card(card: Tag) -> Listing | None:
    href = _card_link(card)
    if not href:
        return None
    if href.startswith("/"):
        href = "https://auto.drom.ru" + href
    item_id = extract_item_id(href)
    if not item_id:
        return None
    title = _txt(card.select_one('[data-ftid="bull_title"]') or card.find("h3")) or "Автомобиль"
    price_tag = card.select_one('[data-ftid="bull_price"]')
    price = parse_price(_txt(price_tag)) if price_tag else None
    if price is None:
        m = _PRICE_RE.search(card.get_text(" ", strip=True))
        price = parse_price(m.group(1)) if m else None
    spec_items = [_txt(t) for t in card.select('[data-ftid="bull_description-item"]')]
    specs = ", ".join(s.strip(" ,") for s in spec_items if s.strip(" ,"))
    if not specs:
        specs = _txt(card.select_one('[data-ftid="component_inline-bull-description"]'))
    location = _txt(card.select_one('[data-ftid="bull_location"]'))
    date = _txt(card.select_one('[data-ftid="bull_date"]'))
    badge = _txt(card.select_one('[data-ftid="bull_label_price-estimation"]')) or _txt(
        card.select_one('[data-ftid="component_price-estimation"]'))
    text = card.get_text(" ", strip=True).lower()
    dealer = bool(card.select_one('[data-ftid*="dealer"]')) or re.search(r"официальный дилер|автосалон|\bдилер\b", text)
    return Listing(
        item_id=item_id, title=clean_text(title, 200), url=normalize_item_url(href), price=price,
        description=badge, address=clean_text(location, 120), date_text=clean_text(date, 40),
        image_url=_image(card), site="drom", specs=clean_text(specs, 300),
        seller_type="Компания" if dealer else "",
    )


def parse_item_page(html: str | None, url: str = "") -> Listing | None:
    if not html:
        return None
    with soup_of(html) as soup:
        return _read_item(soup, url)


def _read_item(soup: BeautifulSoup, url: str) -> Listing | None:
    def meta(prop: str) -> str:
        tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        return str(tag.get("content", "")) if tag else ""

    price = None
    ld_description = ""
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "{}")
        except (ValueError, TypeError):
            continue
        for obj in data if isinstance(data, list) else [data]:
            if not isinstance(obj, dict):
                continue
            offers = obj.get("offers")
            if isinstance(offers, dict) and price is None:
                price = parse_price(str(offers.get("price", "")))
            if obj.get("description") and not ld_description:
                ld_description = str(obj["description"])

    h1 = soup.find("h1")
    title = _txt(h1) or meta("og:title")
    title = re.sub(r"^Продажа\s+", "", title)
    title = re.sub(r"\s+(в|во)\s+[А-ЯЁ][\w\-\s]*$", "", title)
    title = re.sub(r"(\d{4})\s+год$", r"\1", title)

    if price is None:
        price_tag = soup.select_one('[data-ftid="component_price"]') or soup.select_one('[class*="price"]')
        price = parse_price(_txt(price_tag)) if price_tag else None
    if price is None:
        m = _PRICE_RE.search(soup.get_text(" ", strip=True))
        price = parse_price(m.group(1)) if m else None

    params: dict[str, str] = {}
    for tr in soup.select("table tr"):
        th, td = tr.find("th"), tr.find("td")
        if th and td:
            k, v = _txt(th).rstrip(":"), _txt(td)
            if k and v and v not in {"Неизвестно", "Нет данных"} and len(k) < 40:
                params[k] = v

    description = ""
    desc_block = None
    for tag in soup.find_all(string=re.compile(r"^\s*Дополнительно:?\s*$")):
        block = tag.find_parent(["span", "div", "th", "td"])
        nxt = block.find_next_sibling() if block else None
        if nxt:
            desc_block = nxt
            description = clean_multiline(nxt.get_text("\n", strip=True), 3500)
            break
    if not description:
        description = clean_multiline(ld_description or meta("og:description"), 3500)

    # Слова «Автосалоны»/«Дилеры» есть в меню любой страницы Дрома, поэтому верим только разметке продавца
    seller_type = ""
    page_text = text_without(soup, desc_block)
    seller_block = soup.select_one('[data-ftid*="seller"], [data-ftid*="dealer"], [data-ftid*="owner"]')
    own = _txt(seller_block).lower()
    if soup.select_one('[data-ftid*="dealer"]') or re.search(r"автосалон|официальный дилер|компания", own):
        seller_type = "Компания"
    elif re.search(r"\b(?:собственник|частное лицо)\b", page_text, re.I):
        seller_type = "Частное лицо"
    closed = bool(CLOSED_RE.search(page_text[:6000]))

    when = re.search(r"Объявление\s*№?\s*\d+\s+от\s+(\d\d\.\d\d\.\d{4})", page_text)
    date_text = when[1] if when else ""
    age = parse_age(date_text)
    seen = re.sub(r"\D", "", _txt(soup.select_one('[data-ftid*="bull-views"]')))
    city = params.pop("Город", "")
    specs = ", ".join(v for k, v in params.items() if k in {"Двигатель", "Коробка передач", "Привод", "Пробег, км", "Пробег"})
    item_id = extract_item_id(url) if url else None
    if not item_id and not title:
        return None
    image = meta("og:image") or None
    if image and image.startswith("//"):
        image = "https:" + image
    shots = [str(t.get("href") or "") for t in soup.select('[data-ftid*="gallery"] a[href]')]
    shots = [u for u in shots if re.search(r"/photo/|\.(?:jpe?g|webp|png)(?:$|\?)", u, re.I)]
    if not shots:
        shots = [str(t.get("data-src") or t.get("src") or "") for t in soup.select('[data-ftid*="gallery"] img')]
    return Listing(
        images=photo_urls(shots or ([image] if image else [])),
        item_id=item_id or "", title=clean_text(title, 200) or "Автомобиль", url=normalize_item_url(url) if url else "",
        price=price, description=description, address=city, image_url=image, seller_type=seller_type,
        params=params, is_full=True, site="drom", specs=clean_text(specs, 300),
        seller_id=seller_id_from(seller_block), closed=closed, date_text=date_text,
        views=int(seen[:9]) if seen else None, views_days=age.days if age else None,
    )
