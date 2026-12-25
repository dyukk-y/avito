"""Разбор HTML Авито: выдача поиска и страница объявления.

Вёрстка Авито меняется, поэтому у каждого поля несколько запасных способов найти его:
data-marker → микроразметка schema.org → классы по префиксу → мета-теги → данные страницы (state.py).
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
import warnings
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning, Tag

from . import state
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
    # То, что сайт рассказывает сам, а продавец не пишет. Пусто или None — неизвестно
    reserved: bool | None = None   # забронировано другим покупателем
    views: int | None = None       # сколько раз открывали
    views_today: int | None = None
    views_days: int | None = None  # сколько дней объявление висело, когда столько насчитали
    seller_since: str = ""         # «марта 2015» — с какого времени продавец на площадке
    seller_reply: str = ""         # «Отвечает около часа»

    @property
    def text_blob(self) -> str:
        """Весь текст объявления — для анализа."""
        params = " ".join(f"{k}: {v}" for k, v in self.params.items())
        return f"{self.title}\n{self.specs}\n{self.description}\n{params}"


class BlockedError(Exception):
    """Авито показал страницу блокировки/капчи."""


class RestingError(BlockedError):
    """Сайт недавно ограничил доступ. Ждём, не стучимся: каждый новый запрос только продлевает блокировку."""

    def __init__(self, seconds: float) -> None:
        self.seconds = max(1.0, seconds)
        super().__init__(f"жду {int(self.seconds // 60) + 1} мин, чтобы не продлевать блокировку")


# --------------------------------------------------------------- утилиты

log = logging.getLogger(__name__)
_KEEP = re.compile("([№²³½¼¾…™]+)")


def _plain_letters(text: str) -> str:
    """𝐢𝐏𝐡𝐨𝐧𝐞 → iPhone, ａｂｃ → abc. Но «№» остаётся собой, а не становится «No», и «м²» — не «м2»."""
    return state.whole("".join(x if i % 2 else unicodedata.normalize("NFKC", x) for i, x in enumerate(_KEEP.split(text))))


def clean_text(text: str | None, max_length: int | None = None) -> str:
    if not text:
        return ""
    text = _plain_letters(text)
    text = " ".join(text.split())
    if max_length and len(text) > max_length:
        cut = text[:max_length].rsplit(" ", 1)[0]
        text = cut.rstrip(",.;:-") + "…"
    return text


def clean_multiline(text: str | None, max_length: int | None = None) -> str:
    if not text:
        return ""
    lines = [clean_text(line) for line in _plain_letters(text).splitlines()]
    out = "\n".join(line for line in lines if line)
    if max_length and len(out) > max_length:
        out = out[:max_length].rsplit(" ", 1)[0] + "…"
    return out


def parse_price(raw: str | None) -> int | None:
    if not raw:
        return None
    digits = re.sub(r"[^\d]", "", str(raw).split(".")[0])
    if not digits or len(digits) > 40:             # длиннее — уже не цена, а int() на тысячах цифр и вовсе падает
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
    m = re.search(r"\b(\d\d)\.(\d\d)\.(\d{4})\b", t)
    if m:
        try:
            return max(timedelta(0), now - datetime(int(m[3]), int(m[2]), int(m[1])))
        except ValueError:
            return None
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
                   'data-ftid="bull_title"', 'data-marker="catalog-serp"', 'data-marker="snippettitle"', 'pricedetailed', 'buyeritem',
                   '"@type":"product"', '"@type": "product"')
REFUSED = (401, 403, 429, 439)       # 439 — «докажите, что вы не робот» у защиты Авито


def has_content(html: str | None) -> bool:
    low = (html or "").lower()
    return any(m in low for m in CONTENT_MARKERS)


def detect_block(html: str | None, status: int | None = None) -> str | None:
    """Причина блокировки или None, если страница нормальная."""
    if status in REFUSED:
        return f"HTTP {status}"
    if not html:
        return "пустой ответ"
    if has_content(html):
        return None
    head = html[:20000].lower()
    markers = (
        ("доступ ограничен", "Доступ ограничен: проблема с IP"),
        ("проблема с ip", "Доступ ограничен: проблема с IP"),
        ("firewall-", "Антибот-проверка"),
        ("проверка безопасности", "Антибот-проверка"),
        ('"too-many-requests"', "Слишком частые запросы"),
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


def seller_id_of(link: str) -> str:
    m = _SELLER_RE.search(link)
    return (f"u:{m.group(1)}" if m.group(1) else f"b:{m.group(2)}")[:80] if m else ""


def rating_with_reviews(rating: str, reviews: str) -> str:
    """«4,9» и «25 отзывов» → «4,9 (25 отзывов)»: пятёрка по одному отзыву и по сотне — разные вещи."""
    m = re.search(r"\d[\d\s]*отзыв\w*", clean_text(reviews))
    return f"{rating} ({m.group()})" if rating and m and "(" not in rating else rating


def seller_id_from(root: Tag | None) -> str:
    """Профиль продавца из ссылок внутри блока: имя «Иван» есть у тысяч людей, а ссылка — уникальна."""
    if root is None:
        return ""
    for a in root.find_all("a", href=True):
        if who := seller_id_of(str(a["href"])):
            return who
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


warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)       # вместо страницы пришла пара слов — не беда
_HEAVY = re.compile(r"<(script|style|svg)\b([^<>]*)>", re.I)
_CLOSE = {tag: re.compile(rf"</{tag}\s*>", re.I) for tag in ("script", "style", "svg")}


def slim(html: str) -> str:
    """Страница без скриптов, стилей и рисунков: это две трети настоящей страницы, а читать там нечего.

    Данные для наших глаз (state.py) берутся из исходной страницы, разметка для поисковиков (ld+json) остаётся."""
    out, at, endless = [], 0, set()
    for m in _HEAVY.finditer(html):
        tag = m[1].lower()
        if m.start() < at or tag in endless or "ld+json" in m[2].lower() or m[2].endswith("/"):
            continue
        end = _CLOSE[tag].search(html, m.end())
        if end is None:
            endless.add(tag)                     # незакрытый: не ищем конец заново для каждого следующего
            continue
        out.append(html[at:m.start()])
        at = end.end()
    return "".join(out) + html[at:]


@contextmanager
def soup_of(html: str) -> Iterator[BeautifulSoup]:
    """Разобранная страница. После чтения разбираем её на части сами: дерево из ссылок друг на друга весит больше 10 МБ,
    и иначе несколько таких лежали бы в памяти, пока до них не дойдёт сборщик мусора."""
    soup = BeautifulSoup(slim(html), "lxml")
    try:
        yield soup
    finally:
        for part in list(soup.contents):            # у самого soup цепочка элементов не начинается, поэтому по частям
            part.decompose()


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
    with soup_of(html) as soup:
        return _read_search(soup, html)


def _read_search(soup: BeautifulSoup, html: str) -> list[Listing]:
    cards = soup.select('[data-marker="item"]') or soup.select("div[data-item-id]") or _snippets(soup)
    result: list[Listing] = []
    seen: set[str] = set()
    for listing in read_each((c for c in cards if not _in_extra_block(c)), _parse_card):
        if listing.item_id not in seen:
            seen.add(listing.item_id)
            result.append(listing)
    return _with_state(result, html)


def read_each(cards: Iterable, read: Callable[..., Listing | None]) -> Iterator[Listing]:
    """Одна испорченная карточка (битая ссылка, неожиданные данные) не должна лишать человека всей выдачи."""
    for card in cards:
        try:
            listing = read(card)
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            log.warning("Карточка не прочиталась: %r", exc)
            continue
        if listing:
            yield listing


def _snippets(soup: BeautifulSoup) -> list[Tag]:
    """Другой вид выдачи: у карточки нет своей метки, есть только у названия и цены."""
    out = []
    for link in soup.select('a[data-marker="snippetTitle"]'):
        box = link.find_parent(lambda t: t.name in ("div", "article", "li")
                               and t.select_one('[data-marker^="snippetPrice"]') is not None)
        if box is not None and len(box.select('a[data-marker="snippetTitle"]')) == 1:
            out.append(box)
    return out


def _with_state(cards: list[Listing], html: str) -> list[Listing]:
    """Бронь видна только в данных страницы. А если вёрстку поменяли — берём оттуда и карточки целиком, и потерянные поля."""
    def missing(name: str) -> bool:
        return sum(1 for c in cards if not getattr(c, name)) * 2 > len(cards)

    lost = [name for name in ("price", "address", "date_text", "image_url", "description") if missing(name)]
    data = {l.item_id: l for l in read_each(state.offers(html), _from_offer)}
    if not cards:
        return list(data.values())
    return [replace(c, reserved=data[c.item_id].reserved, seller_id=c.seller_id or data[c.item_id].seller_id,
                    **{name: getattr(c, name) or getattr(data[c.item_id], name) for name in lost}) if c.item_id in data else c
            for c in cards]


def _from_offer(x: dict) -> Listing:
    path = str(x.get("urlPath") or x.get("url"))
    seller_id, company = state.offer_seller(x)
    return Listing(item_id=str(x["id"]), title=clean_text(x["title"], 200) or "Без названия",
                   url=normalize_item_url(path if path.startswith("http") else BASE + path), price=state.offer_price(x),
                   description=clean_text(state.plain(x.get("description")), 600), address=clean_text(state.offer_place(x), 150),
                   date_text=state.offer_date(x), image_url=next(iter(photo_urls([state.offer_photo(x)])), None),
                   seller_type="Компания" if company else "", seller_id=seller_id, reserved=state.reserved(x))


def _parse_card(card: Tag) -> Listing | None:
    link = card.select_one('a[data-marker="item-title"], a[data-marker="snippetTitle"]') or card.select_one('a[itemprop="url"]')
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
        price_tag = card.select_one('[data-marker="item-price"], [data-marker="snippetPriceValue"], [data-marker="snippetPrice"]')
        price = parse_price(price_tag.get_text(" ", strip=True)) if price_tag else None

    desc = _attr(card.select_one('meta[itemprop="description"]'), "content")
    if not desc:
        block = (card.select_one('[data-marker="item-description"]') or _find_by_class_prefix(card, "descriptionStep")
                 or _find_by_class_prefix(card, "bottomBlock"))
        desc = block.get_text(" ", strip=True) if block else ""

    addr_tag = (card.select_one('[data-marker="item-address"], [data-marker="item-location"], [data-marker="snippetLocation"]')
                or _find_by_class_prefix(card, "geo-root")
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

def photo_urls(raw: list[str]) -> list[str]:
    """Только настоящие адреса картинок, без повторов."""
    out: list[str] = []
    for url in raw:
        url = "https:" + url if url.startswith("//") else url
        if re.match(r"https://[^\s\"'<>]+$", url) and url not in out:
            out.append(url)
    return out[:MAX_PHOTOS]


def item_photos(soup: BeautifulSoup, datas: list, main: str | None) -> list[str]:
    """Все фото: из данных страницы, а если их нет — из галереи и разметки для поисковиков."""
    for data in datas:
        if found := photo_urls(state.gallery(data)):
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
    with soup_of(html) as soup:
        return _read_item(soup, html, url)


def _read_item(soup: BeautifulSoup, html: str, url: str) -> Listing | None:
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
    datas = list(state.blobs(html))
    facts = state.item(datas, item_id or "") or {}
    item_id = item_id or facts.get("id")
    title = title or clean_text(facts.get("title"), 200)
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
        description = clean_multiline(facts.get("description"), 3500) or clean_text(meta("og:description") or meta("description"), 3500)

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
    closed = bool(soup.select_one('[data-marker^="item-view/closed"]')) or (
        bool(CLOSED_RE.search(around[:6000])) if facts.get("closed") is None else facts["closed"])

    image = meta("og:image") or None
    price = price or facts.get("price")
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

    def views(marker: str, name: str) -> int | None:
        tag = soup.select_one(f'[data-marker="item-view/{marker}"]')
        digits = re.sub(r"\D", "", tag.get_text()) if tag else ""
        return int(digits[:9]) if digits else facts.get(name)

    shots = item_photos(soup, datas, image)
    date_text = clean_text(date_tag.get_text(" ", strip=True).lstrip("· ") if date_tag else facts.get("date_text"), 60)
    age = parse_age(date_text)
    rating = clean_text(rating_tag.get_text(" ", strip=True) if rating_tag else facts.get("seller_rating"), 20)
    return Listing(
        item_id=str(item_id or ""),
        title=title or "Без названия",
        url=normalize_item_url(url) if url else (f"{BASE}/{item_id}" if item_id else ""),
        price=price,
        description=description,
        address=clean_text(addr_tag.get_text(" ", strip=True) if addr_tag else facts.get("address"), 200),
        date_text=date_text,
        image_url=image or next(iter(shots), None),
        images=shots,
        seller=clean_text(seller_tag.get_text(" ", strip=True) if seller_tag else facts.get("seller"), 80),
        seller_type=clean_text(seller_label.get_text(" ", strip=True) if seller_label else facts.get("seller_type"), 40),
        seller_rating=rating_with_reviews(rating, facts.get("reviews", "")),
        has_delivery=has_delivery,
        params=params or facts.get("params") or {},
        is_full=True,
        seller_id=(seller_id_from(seller_block) or (seller_id_from(seller_tag.parent) if seller_tag and seller_tag.parent else "")
                   or seller_id_of(facts.get("seller_link", ""))),
        closed=closed, reserved=facts.get("reserved"),
        views=views("total-views", "views"), views_today=views("today-views", "views_today"), views_days=age.days if age else None,
        seller_since=facts.get("seller_since", ""), seller_reply=clean_text(facts.get("seller_reply"), 60),
    )
