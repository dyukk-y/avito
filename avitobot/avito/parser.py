"""Разбор HTML Авито: выдача поиска и страница объявления.

Вёрстка Авито меняется, поэтому у каждого поля несколько запасных способов найти его:
data-marker → микроразметка schema.org → классы по префиксу → мета-теги.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import unquote

from bs4 import BeautifulSoup, Tag

from .urls import extract_item_id, normalize_item_url

BASE = "https://www.avito.ru"


@dataclass
class Listing:
    item_id: str
    title: str
    url: str
    price: int | None = None
    description: str = ""
    address: str = ""
    date_text: str = ""
    image_url: str | None = None
    seller: str = ""
    seller_type: str = ""          # «Частное лицо» / «Компания» / «Магазин»
    seller_rating: str = ""
    has_delivery: bool = False
    params: dict[str, str] = field(default_factory=dict)
    is_full: bool = False          # данные со страницы объявления (а не из выдачи)
    site: str = "avito"            # avito | drom
    seller_id: str = ""            # профиль продавца: «u:<хэш>» или «b:<магазин>»
    closed: bool = False           # страница открылась, но объявление снято с публикации
    images: list[str] = field(default_factory=list)      # все фото объявления, первое — главное
    specs: str = ""                # «2.5 л, бензин, АКПП, 4WD, 85 тыс. км» — характеристики из карточки

    @property
    def text_blob(self) -> str:
        """Весь текст объявления — для анализа."""
        params = " ".join(f"{k}: {v}" for k, v in self.params.items())
        return f"{self.title}\n{self.specs}\n{self.description}\n{params}"


class BlockedError(Exception):
    """Авито показал страницу блокировки/капчи."""


# --------------------------------------------------------------- утилиты

def clean_text(text: str | None, max_length: int | None = None) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).replace(" ", " ")
    text = " ".join(text.split())
    if max_length and len(text) > max_length:
        cut = text[:max_length].rsplit(" ", 1)[0]
        text = cut.rstrip(",.;:-") + "…"
    return text


def clean_multiline(text: str | None, max_length: int | None = None) -> str:
    if not text:
        return ""
    lines = [clean_text(line) for line in unicodedata.normalize("NFKC", text).splitlines()]
    out = "\n".join(line for line in lines if line)
    if max_length and len(out) > max_length:
        out = out[:max_length].rsplit(" ", 1)[0] + "…"
    return out


def parse_price(raw: str | None) -> int | None:
    if not raw:
        return None
    digits = re.sub(r"[^\d]", "", str(raw).split(".")[0])
    if not digits:
        return None
    value = int(digits)
    return value if 0 < value < 10**11 else None


_MONTHS = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7,
           "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12}
_UNITS = {
    "секунд": timedelta(seconds=1), "минут": timedelta(minutes=1), "час": timedelta(hours=1),
    "дн": timedelta(days=1), "день": timedelta(days=1), "недел": timedelta(weeks=1),
    "месяц": timedelta(days=30), "год": timedelta(days=365), "лет": timedelta(days=365),
}


def parse_age(date_text: str | None, now: datetime | None = None) -> timedelta | None:
    """«5 минут назад» → 5 минут; «вчера» → ~1 день; «12 мая» → разница до даты. None — не понятно."""
    if not date_text:
        return None
    t = date_text.lower().strip()
    now = now or datetime.now()
    if "только что" in t or "сейчас" in t:
        return timedelta(0)
    m = re.search(r"(\d+)?\s*(секунд\w*|минут\w*|час\w*|дн\w*|день|недел\w*|месяц\w*|год\w*|лет)\s+назад", t)
    if m:
        n = int(m.group(1)) if m.group(1) else 1
        unit = m.group(2)
        for key, delta in _UNITS.items():
            if unit.startswith(key):
                return delta * n
    if "сегодня" in t:
        return timedelta(hours=1)
    if "вчера" in t:
        return timedelta(days=1)
    m = re.search(r"(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?", t)
    if m and m.group(2) in _MONTHS:
        year = int(m.group(3)) if m.group(3) else now.year
        try:
            dt = datetime(year, _MONTHS[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
        if dt > now:
            dt = dt.replace(year=dt.year - 1)
        return now - dt
    return None


# Признаки нормальной страницы: если они есть, слово «captcha» где-то в скриптах — не блокировка
CONTENT_MARKERS = ('data-marker="item"', 'data-marker="item-view', 'data-ftid="bulls-list_bull"',
                   'data-ftid="bull_title"', 'data-marker="catalog-serp"', '"@type":"product"', '"@type": "product"')


def detect_block(html: str | None, status: int | None = None) -> str | None:
    """Причина блокировки или None, если страница нормальная."""
    if status in (403, 429):
        return f"HTTP {status}"
    if not html:
        return "пустой ответ"
    low = html.lower()
    if any(m in low for m in CONTENT_MARKERS):
        return None
    head = low[:20000]
    markers = (
        ("доступ ограничен", "Доступ ограничен: проблема с IP"),
        ("проблема с ip", "Доступ ограничен: проблема с IP"),
        ("firewall-title", "Антибот-проверка"),
        ("geetest", "Капча"),
        ("captcha", "Капча"),
        ("вы робот", "Капча"),
    )
    for needle, reason in markers:
        if needle in head:
            return reason
    return None


def _attr(tag: Tag | None, name: str) -> str:
    if tag is None:
        return ""
    val = tag.get(name)
    if isinstance(val, list):
        val = " ".join(val)
    return str(val or "")


_SELLER_RE = re.compile(r"/user/([\w-]{6,})(?:/|$|\?)|/brands/([\w.-]{2,})(?:/|$|\?)")


def seller_id_from(root: Tag | None) -> str:
    """Профиль продавца из ссылок внутри блока: имя «Иван» есть у тысяч людей, а ссылка — уникальна."""
    if root is None:
        return ""
    for a in root.find_all("a", href=True):
        m = _SELLER_RE.search(str(a["href"]))
        if m:
            return (f"u:{m.group(1)}" if m.group(1) else f"b:{m.group(2)}")[:80]
    return ""


CLOSED_RE = re.compile(r"снят[оа]?\s+с\s+(?:публикации|продажи)|"
                       r"объявление\s+(?:закрыто|удалено|в\s+архиве|находится\s+в\s+архиве|неактивно)|"
                       r"автомобиль\s+продан|товар\s+(?:уже\s+)?продан", re.I)


def text_without(soup: BeautifulSoup, block: Tag | None) -> str:
    """Текст страницы без описания продавца: служебные надписи сайта не путаем с тем, что написал человек."""
    text = soup.get_text(" ", strip=True)
    own = block.get_text(" ", strip=True) if block is not None else ""
    return text.replace(own, " ", 1) if own else text


def _find_by_class_prefix(root: Tag, prefix: str, name: str | None = None) -> Tag | None:
    pattern = re.compile(rf"(^|[-_]){re.escape(prefix)}")
    return root.find(name, class_=lambda c: bool(c) and any(pattern.search(x) for x in (c.split() if isinstance(c, str) else c)))


def _best_image(card: Tag) -> str | None:
    img = card.select_one('[data-marker="item-photo"] img') or card.find("img")
    if not img:
        return None
    srcset = _attr(img, "srcset")
    if srcset:
        best, best_w = None, -1
        for part in srcset.split(","):
            bits = part.strip().split()
            if not bits:
                continue
            w = int(re.sub(r"\D", "", bits[1]) or 0) if len(bits) > 1 else 0
            if w > best_w:
                best, best_w = bits[0], w
        if best and best.startswith("http"):
            return best
    src = _attr(img, "src") or _attr(img, "data-src")
    return src if src.startswith("http") else None


def _in_extra_block(card: Tag) -> bool:
    """Карточки из блоков «из других городов»/«похожие» — не основная выдача."""
    for parent in card.parents:
        if not isinstance(parent, Tag):
            continue
        marker = _attr(parent, "data-marker").lower()
        classes = _attr(parent, "class").lower()
        if "extra" in marker or "items-extra" in classes or "itemsextra" in classes:
            return True
        if marker in {"catalog-serp"}:
            return False
    return False


# --------------------------------------------------------------- выдача

def parse_search(html: str | None) -> list[Listing]:
    if not html:
        return []
    soup = BeautifulSoup(html, "lxml")
    cards = soup.select('div[data-marker="item"]') or soup.select('[data-marker="item"]')
    result: list[Listing] = []
    seen: set[str] = set()
    for card in cards:
        if _in_extra_block(card):
            continue
        listing = _parse_card(card)
        if listing and listing.item_id not in seen:
            seen.add(listing.item_id)
            result.append(listing)
    return result


def _parse_card(card: Tag) -> Listing | None:
    link = card.select_one('a[data-marker="item-title"]') or card.select_one('a[itemprop="url"]')
    href = _attr(link, "href")
    url = normalize_item_url(href if href.startswith("http") else BASE + href) if href else ""
    item_id = _attr(card, "data-item-id") or (extract_item_id(url) if url else None)
    if not item_id:
        return None

    title = _attr(link, "title")
    if not title:
        name = card.select_one('[itemprop="name"]') or link
        title = name.get_text(" ", strip=True) if name else ""
    title = clean_text(title, 200) or "Без названия"

    price_meta = card.select_one('meta[itemprop="price"]')
    price = parse_price(_attr(price_meta, "content"))
    if price is None:
        price_tag = card.select_one('[data-marker="item-price"]')
        price = parse_price(price_tag.get_text(" ", strip=True)) if price_tag else None

    desc = _attr(card.select_one('meta[itemprop="description"]'), "content")
    if not desc:
        block = _find_by_class_prefix(card, "descriptionStep") or _find_by_class_prefix(card, "bottomBlock")
        desc = block.get_text(" ", strip=True) if block else ""

    addr_tag = (card.select_one('[data-marker="item-address"]') or _find_by_class_prefix(card, "geo-root")
                or _find_by_class_prefix(card, "geo-address"))
    date_tag = card.select_one('[data-marker="item-date"]')

    seller_tag = card.select_one('[data-marker="item-line"]') or _find_by_class_prefix(card, "userInfoStep")
    badges = " ".join(t.get_text(" ", strip=True) for t in card.select('[data-marker*="badge"]')).lower()
    card_text = card.get_text(" ", strip=True).lower()
    seller_text = clean_text(seller_tag.get_text(" ", strip=True) if seller_tag else "", 80)
    company = re.search(r"реквизиты проверены|\bкомпания\b|\bмагазин\b|официальный дилер|автосалон",
                        f"{seller_text} {badges}".lower())

    return Listing(
        item_id=str(item_id),
        title=title,
        url=url or f"{BASE}/{item_id}",
        price=price,
        description=clean_text(desc, 600),
        address=clean_text(addr_tag.get_text(" ", strip=True) if addr_tag else "", 150),
        date_text=clean_text(date_tag.get_text(" ", strip=True) if date_tag else "", 40),
        image_url=_best_image(card),
        seller=seller_text,
        seller_type="Компания" if company else "",
        seller_id=seller_id_from(card),
        has_delivery="доставк" in badges or "авито доставка" in card_text,
    )


# --------------------------------------------------------------- фото объявления

MAX_PHOTOS = 20
_STATE = re.compile(r"""window\.__(?:initialData|preloadedState)__\s*=\s*("(?:[^"\\]|\\.)*")|"""
                    r"""__staticRouterHydrationData\s*=\s*JSON\.parse\(("(?:[^"\\]|\\.)*")\)""")
_SIZE = re.compile(r"(\d{2,4})x(\d{2,4})")
_NOT_OURS = re.compile(r"similar|recommend|related|other|banner|seller|shop|avatar", re.I)


def photo_urls(raw: list[str]) -> list[str]:
    """Только настоящие адреса картинок, без повторов."""
    out: list[str] = []
    for url in raw:
        url = "https:" + url if url.startswith("//") else url
        if re.match(r"https://[^\s\"'<>]+$", url) and url not in out:
            out.append(url)
    return out[:MAX_PHOTOS]


def _biggest(sizes: dict) -> str:
    """{"640x480": адрес, "1280x960": адрес} → самая крупная, но не больше полутора тысяч точек."""
    best = (0, "")
    for key, url in sizes.items():
        m = _SIZE.fullmatch(str(key))
        if m and isinstance(url, str) and url.startswith(("http", "//")) and best[0] < int(m[1]) <= 1600:
            best = (int(m[1]), url)
    return best[1]


def _photo_of(x) -> str:
    """Одно фото в данных страницы: размеры лежат прямо в нём или внутри urls / sizes."""
    if not isinstance(x, dict):
        return ""
    return next((u for d in (x, x.get("urls"), x.get("sizes")) if isinstance(d, dict) and (u := _biggest(d))), "")


def _gallery(node, inside: bool = False, depth: int = 0) -> list[str]:
    """Набор фото из данных страницы. Смотрим только внутрь самого объявления: рядом лежат картинки похожих."""
    if depth > 14:
        return []
    if isinstance(node, list):
        if inside and (found := [u for x in node if (u := _photo_of(x))]):
            return found
        children = [("", x) for x in node]
    elif isinstance(node, dict):
        children = [(k, x) for k, x in node.items() if not _NOT_OURS.search(str(k))]
    else:
        return []
    for key, x in children:
        if found := _gallery(x, inside or key in ("buyerItem", "item", "galleryInfo"), depth + 1):
            return found
    return []


def item_photos(soup: BeautifulSoup, html: str, main: str | None) -> list[str]:
    """Все фото: из данных страницы, а если их нет — из галереи и разметки для поисковиков."""
    for m in _STATE.finditer(html):
        try:
            text = json.loads(m.group(1) or m.group(2))
            data = json.loads(unquote(text) if text.lstrip().startswith("%") else text)
        except (ValueError, TypeError):
            continue
        found = photo_urls(_gallery(data))
        if found:
            return found
    frames = soup.select('[data-marker*="gallery"] [data-url], [data-marker^="image-frame"][data-url]')
    urls = [_attr(t, "data-url") for t in frames]
    if len(urls) < 2:
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                data = json.loads(script.string or "{}")
            except (ValueError, TypeError):
                continue
            images = data.get("image") if isinstance(data, dict) and data.get("@type") in ("Product", "Car", "Vehicle", "Offer") else None
            if isinstance(images, list):
                urls += [x if isinstance(x, str) else str(x.get("contentUrl") or x.get("url") or "")
                         for x in images if isinstance(x, (str, dict))]
                break
    return photo_urls(urls or ([main] if main else []))


# --------------------------------------------------------------- страница объявления

def parse_item_page(html: str | None, url: str = "") -> Listing | None:
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")

    def meta(prop: str) -> str:
        tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        return _attr(tag, "content")

    title_tag = soup.select_one('[data-marker="item-view/title-info"]') or soup.select_one('h1[itemprop="name"]') or soup.find("h1")
    title = clean_text(title_tag.get_text(" ", strip=True) if title_tag else meta("og:title"), 200)

    item_id = extract_item_id(url) if url else None
    if not item_id:
        id_tag = soup.select_one('[data-marker="item-view/item-id"]')
        if id_tag:
            m = re.search(r"\d{7,12}", id_tag.get_text())
            item_id = m.group(0) if m else None
    if not item_id:
        m = re.search(r'"itemId"\s*:\s*(\d{7,12})', html)
        item_id = m.group(1) if m else None
    if not title and not item_id:
        return None

    price = None
    for sel in ('[data-marker="item-view/item-price"]', '[itemprop="price"]', 'meta[itemprop="price"]'):
        tag = soup.select_one(sel)
        if tag:
            price = parse_price(_attr(tag, "content")) or parse_price(tag.get_text(" ", strip=True))
            if price:
                break

    desc_tag = (soup.select_one('[data-marker="item-view/item-description"]')
                or soup.select_one('[itemprop="description"]'))
    if desc_tag:
        for br in desc_tag.find_all("br"):
            br.replace_with("\n")
        for p in desc_tag.find_all("p"):
            p.insert_after("\n")
        description = clean_multiline(desc_tag.get_text(), 3500)
    else:
        description = clean_text(meta("og:description") or meta("description"), 3500)

    params: dict[str, str] = {}
    param_items = (soup.select('[data-marker="item-view/item-params"] li')
                   or soup.select('ul[class*="params-paramsList"] li')
                   or soup.select('[class*="params-paramsList"] li'))
    for li in param_items:
        text = clean_text(li.get_text(" ", strip=True))
        if ":" in text:
            k, v = text.split(":", 1)
            if k.strip() and v.strip():
                params[k.strip()] = v.strip()

    addr_tag = (soup.select_one('[itemprop="address"]') or soup.select_one('[data-marker="item-view/item-address"]')
                or _find_by_class_prefix(soup, "item-address"))
    date_tag = soup.select_one('[data-marker="item-view/item-date"]')
    seller_tag = soup.select_one('[data-marker="seller-info/name"]')
    seller_label = soup.select_one('[data-marker="seller-info/label"]')
    rating_tag = soup.select_one('[data-marker="seller-info/score"]') or soup.select_one('[data-marker="seller-rating/score"]')

    page_text = soup.get_text(" ", strip=True).lower()
    has_delivery = "авито доставк" in page_text or "доставка от" in page_text

    seller_block = (soup.select_one('[data-marker="item-view/seller-info"]')
                    or soup.select_one('[data-marker="seller-link/link"]') or seller_tag)
    if seller_block is not None and seller_block.name == "a":
        seller_block = seller_block.parent
    # «снято с публикации» ищем вне описания: в тексте продавца эти слова ничего не значат
    around = text_without(soup, desc_tag)
    closed = bool(soup.select_one('[data-marker^="item-view/closed"]')) or bool(CLOSED_RE.search(around[:6000]))

    image = meta("og:image") or None
    if price is None:  # запасной вариант — JSON-LD
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                data = json.loads(script.string or "{}")
            except (ValueError, TypeError):
                continue
            offers = data.get("offers") if isinstance(data, dict) else None
            if isinstance(offers, dict):
                price = parse_price(str(offers.get("price", "")))
                if price:
                    break

    return Listing(
        item_id=str(item_id or ""),
        title=title or "Без названия",
        url=normalize_item_url(url) if url else (f"{BASE}/{item_id}" if item_id else ""),
        price=price,
        description=description,
        address=clean_text(addr_tag.get_text(" ", strip=True) if addr_tag else "", 200),
        date_text=clean_text(date_tag.get_text(" ", strip=True).lstrip("· ") if date_tag else "", 60),
        image_url=image,
        images=item_photos(soup, html, image),
        seller=clean_text(seller_tag.get_text(" ", strip=True) if seller_tag else "", 80),
        seller_type=clean_text(seller_label.get_text(" ", strip=True) if seller_label else "", 40),
        seller_rating=clean_text(rating_tag.get_text(" ", strip=True) if rating_tag else "", 20),
        has_delivery=has_delivery,
        params=params,
        is_full=True,
        seller_id=seller_id_from(seller_block) or (seller_id_from(seller_tag.parent) if seller_tag and seller_tag.parent else ""),
        closed=closed,
    )
