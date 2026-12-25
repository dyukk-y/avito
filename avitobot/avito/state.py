"""Данные, которые Авито кладёт в страницу рядом с вёрсткой (JSON для собственных скриптов).

Вёрстка меняется чаще, чем данные, поэтому это запасной способ прочитать выдачу и основной — достать все фото, просмотры,
сведения о продавце и то, снято ли объявление. Имена полей сверены с открытыми проектами avito-shopping-mcp и avito-sdk.
Устройство данных тоже может поменяться, так что ничего не ищем по точному пути: только по характерным полям.
"""
from __future__ import annotations

import json
import re
import time
from collections import deque
from collections.abc import Iterator
from html import unescape
from urllib.parse import unquote

_WINDOW = re.compile(r"__(?:initialData__|preloadedState__|staticRouterHydrationData)\s*=\s*(?:JSON\.parse\(\s*)?(?=[\"'{\[])")
_QUOTED = re.compile(r"'((?:[^'\\]|\\.)*)'", re.S)
_ESCAPED = re.compile(r"\\.|\"", re.S)
_DECODER = json.JSONDecoder(strict=False)
_SCRIPT = re.compile(r"<script\b([^<>]*)>", re.I)
_SCRIPT_END = re.compile(r"</script", re.I)
_JSON_TYPE = re.compile(r"""type\s*=\s*["']?(?:mime/invalid|application/json)""", re.I)
_FOREIGN = re.compile(r"similar|recommend|related|other|extra|banner|viewed|favou?rite|seller|shop", re.I)
_SIZE = re.compile(r"(\d{2,4})x(\d{2,4})")
_PROFILE = re.compile(r"/user/([\w-]{6,})|/brands/([\w.-]{2,})")
MAX_NODES = 300_000


def _load(text: str):
    text = text.strip()
    if text.startswith("%"):
        text = unquote(text)
    if text[:1] not in ("{", "["):
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _requote(m: re.Match) -> str:
    """Строка JavaScript в одинарных кавычках → то же самое в двойных."""
    return {'"': '\\"', "\\'": "'"}.get(m[0], m[0])


def _value(html: str, at: int):
    """Что присвоено переменной: объект, строка в двойных или одинарных кавычках."""
    try:
        if html[at] == "'":
            m = _QUOTED.match(html, at)
            return json.loads('"' + _ESCAPED.sub(_requote, m[1]) + '"', strict=False) if m else None
        return _DECODER.raw_decode(html, at)[0]
    except (ValueError, RecursionError):
        return None


def blobs(html: str) -> Iterator[object]:
    """Все наборы данных страницы по очереди."""
    for m in _WINDOW.finditer(html):
        data = _value(html, m.end())
        if isinstance(data, str):
            data = _load(data)
        if isinstance(data, (dict, list)):
            yield data
    for m in _SCRIPT.finditer(html):
        if not _JSON_TYPE.search(m[1]):
            continue
        end = _SCRIPT_END.search(html, m.end())
        if end is None:
            return                                       # страница оборвалась на полуслове
        text = html[m.end():end.start()]
        if (data := _load(unescape(text)) or _load(text)) is not None:
            yield data


# --------------------------------------------------------------- выдача

def _is_offer(x) -> bool:
    return (isinstance(x, dict) and str(x.get("id") or "").isdigit() and isinstance(x.get("title"), str)
            and isinstance(x.get("urlPath") or x.get("url"), str))


def offers(html: str) -> list[dict]:
    """Объявления основной выдачи — без блоков «похожие» и «из других городов»."""
    best: list[dict] = []
    for data in blobs(html):
        queue, seen = deque([data]), 0                 # вширь: выдача лежит неглубоко, а под ней — тысячи мелочей
        while queue and seen < MAX_NODES:
            node = queue.popleft()
            seen += 1
            if isinstance(node, dict):
                catalog = node.get("catalog")
                main = catalog.get("items") if isinstance(catalog, dict) else None
                if isinstance(main, list) and (found := [x for x in main if _is_offer(x)]):
                    return found
                inside = [x for k, x in node.items() if isinstance(x, (dict, list)) and not _FOREIGN.search(str(k))]
            else:
                inside = [x for x in node if isinstance(x, (dict, list))]
            found = [x for x in inside if _is_offer(x)]
            if len(found) > len(best):
                best = found
            elif not found:
                queue.extend(inside)
    return best


def offer_price(x: dict) -> int | None:
    if isinstance(x.get("priceDetailed"), dict) and x["priceDetailed"].get("hasValue") is False:
        return None                                    # «Цена не указана»: рядом бывает ноль или заглушка
    for p in (x.get("priceDetailed"), x.get("price")):
        value = p.get("value") if isinstance(p, dict) else p
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 10**11:
            return int(value)
    return None


def offer_place(x: dict) -> str:
    geo = x.get("geo") if isinstance(x.get("geo"), dict) else {}
    refs = geo.get("geoReferences") if isinstance(geo.get("geoReferences"), list) else []
    near = refs[0].get("content") if refs and isinstance(refs[0], dict) else ""
    detail, town = x.get("addressDetailed"), x.get("location")
    options = (geo.get("formattedAddress"), near, detail.get("locationName") if isinstance(detail, dict) else "",
               town.get("name") if isinstance(town, dict) else "")
    return next((v for v in options if isinstance(v, str) and v.strip()), "")


def offer_date(x: dict, now: float | None = None) -> str:
    """Метка времени → «5 минут назад», как пишет сам сайт."""
    stamp = x.get("sortTimeStamp")
    if not isinstance(stamp, (int, float)) or isinstance(stamp, bool) or stamp <= 0:
        return ""
    sec = (now or time.time()) - (stamp / 1000 if stamp > 10**11 else stamp)
    if not -3600 < sec < 20 * 365 * 86400:
        return ""
    if sec < 60:
        return "только что"
    if sec < 3600:
        return _ago(sec // 60, "минуту", "минуты", "минут")
    return _ago(sec // 3600, "час", "часа", "часов") if sec < 86400 else _ago(sec // 86400, "день", "дня", "дней")


def _ago(n: float, one: str, few: str, many: str) -> str:
    n = int(n)
    word = many if n % 100 in range(11, 15) else one if n % 10 == 1 else few if n % 10 in (2, 3, 4) else many
    return f"{n} {word} назад"


def offer_photo(x: dict) -> str:
    images = x.get("images")
    first = images[0] if isinstance(images, list) and images else None
    return photo_of(first) or (first if isinstance(first, str) else "")


def offer_seller(x: dict) -> tuple[str, bool]:
    """(профиль продавца, компания ли это)."""
    text = json.dumps(x.get("iva") or x.get("sellerInfo") or {}, ensure_ascii=False)
    m = _PROFILE.search(text)
    who = "" if not m else (f"u:{m.group(1)}" if m.group(1) else f"b:{m.group(2)}")[:80]
    return who, who.startswith("b:") or "Реквизиты проверены" in text


def reserved(*places) -> bool | None:
    """Забронировано ли другим покупателем. None — страница об этом не говорит."""
    known = [p["isReserved"] for p in places if isinstance(p, dict) and isinstance(p.get("isReserved"), bool)]
    return any(known) if known else None


# --------------------------------------------------------------- страница объявления

_BREAK = re.compile(r"<\s*(?:br|/p|/div|/li|/h\d)\b[^>]*>", re.I)
_TAG = re.compile(r"<[^>]*>")
_MONTHS = ("янв января", "фев февраля", "мар марта", "апр апреля", "мая мая", "май мая", "июн июня", "июл июля", "авг августа",
           "сен сентября", "окт октября", "ноя ноября", "дек декабря")


def whole(text: str) -> str:
    """Без половинок смайликов: текст обрезали посреди символа, а такое не записать в базу и не отправить."""
    return text.encode("utf-8", "ignore").decode("utf-8")


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _str(x) -> str:
    return whole(x).strip() if isinstance(x, str) else ""


def _int(x) -> int | None:
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x < 10**11 else None


def plain(html) -> str:
    return unescape(_TAG.sub("", _BREAK.sub("\n", _str(html))))


def item(datas: list, item_id: str = "") -> dict | None:
    """Всё об объявлении из данных его страницы: {«price»: …, «params»: …}. None — данных нет."""
    for data in datas:
        queue, seen = deque([data]), 0
        while queue and seen < MAX_NODES // 10:
            node = queue.popleft()
            seen += 1
            if isinstance(node, dict):
                page = node if isinstance(node.get("buyerItem"), dict) else None
                buyer = _dict(page["buyerItem"]) if page else node
                own = _dict(buyer.get("item"))
                if _str(own.get("title")) and own.get("id") and item_id in ("", str(own["id"])) and (
                        page or any(k in own for k in ("description", "formattedPrice", "imageUrls"))):
                    return _facts(buyer, own)
                queue.extend(x for k, x in node.items() if isinstance(x, (dict, list)) and not _FOREIGN.search(str(k)))
            elif isinstance(node, list):
                queue.extend(x for x in node if isinstance(x, (dict, list)))
    return None


def _facts(buyer: dict, own: dict) -> dict:
    price, geo = _dict(own.get("formattedPrice")), _dict(own.get("geo"))
    who, rating, views = _dict(buyer.get("seller")), _dict(buyer.get("rating")), _dict(buyer.get("viewStat"))
    rows = _dict(buyer.get("paramsBlock")).get("items")
    params = {_str(r.get("title")).rstrip(":"): plain(r.get("description")).strip() for r in rows if isinstance(r, dict)
              } if isinstance(rows, list) else {}
    company = who.get("isCompany") if isinstance(who.get("isCompany"), bool) else buyer.get("isCompany")
    kind = (_str(_dict(who.get("labels")).get("nominative"))
            or ("Компания" if company is True else "Частное лицо" if company is False else ""))
    score = rating.get("scoreFloat")
    # закрыто ли: сайт говорит об этом прямо, гадать по словам на странице не нужно
    active, note = own.get("isActive"), buyer.get("closedItem")
    closed = None
    if own.get("isClosed") is True or own.get("isExpired") is True or active is False or (note and active is not True):
        closed = True
    elif any(isinstance(x, bool) for x in (active, note, own.get("isClosed"))):
        closed = False
    return {
        "id": str(own["id"]), "title": _str(own["title"]),
        "price": None if price.get("isHasValue") is False else _int(own.get("price")) or _int(price.get("value")) or None,
        "description": plain(own.get("description")), "params": {k: v for k, v in params.items() if k and v},
        "address": _str(own.get("address")) or _str(geo.get("address")) or _str(geo.get("formattedAddress")),
        "date_text": _str(own.get("sortFormatedDate")) or offer_date(own), "closed": closed, "reserved": reserved(own, buyer),
        "views": _int(views.get("totalViews")), "views_today": _int(views.get("todayViews")),
        "seller": _str(who.get("name")), "seller_type": kind, "seller_since": since(_str(who.get("tenureSince"))),
        "seller_reply": _str(who.get("replyTimeText")), "reviews": _str(rating.get("summary")),
        "seller_rating": f"{score:.1f}".replace(".", ",") if isinstance(score, (int, float)) and 0 < score <= 5 else "",
        "seller_link": _str(_dict(buyer.get("publicProfile")).get("link")) or _str(who.get("shopUrl")),
    }


def since(text: str) -> str:
    """«На Авито с марта 2015», «2015-03-01» → «марта 2015», «2015» → «2015 года»."""
    m = re.search(r"(?:19|20)\d\d", text)
    if not m:
        return ""
    low = text.lower()
    month = next((full for short, full in (x.split() for x in _MONTHS) if short in low), "")
    if not month and (n := re.search(r"(?:19|20)\d\d-(\d\d)|\b(\d\d)\.(?:19|20)\d\d", text)):
        i = int(n[1] or n[2])
        month = [x.split()[1] for x in _MONTHS if x != "май мая"][i - 1] if 1 <= i <= 12 else ""
    return f"{month} {m[0]}" if month else f"{m[0]} года"


# --------------------------------------------------------------- фото

def _biggest(sizes: dict) -> str:
    """{"640x480": адрес, "1280x960": адрес} → самая крупная, но не больше полутора тысяч точек."""
    best = (0, "")
    for key, url in sizes.items():
        m = _SIZE.fullmatch(str(key))
        if m and isinstance(url, str) and url.startswith(("http", "//")) and best[0] < int(m[1]) <= 1600:
            best = (int(m[1]), url)
    return best[1]


def photo_of(x) -> str:
    """Одно фото в данных страницы: размеры лежат прямо в нём или внутри urls / sizes."""
    if not isinstance(x, dict):
        return ""
    return next((u for d in (x, x.get("urls"), x.get("sizes")) if isinstance(d, dict) and (u := _biggest(d))), "")


_NOT_OURS = re.compile(r"similar|recommend|related|other|banner|seller|shop|avatar", re.I)


def gallery(node, inside: bool = False, depth: int = 0) -> list[str]:
    """Набор фото из данных страницы. Смотрим только внутрь самого объявления: рядом лежат картинки похожих."""
    if depth > 14:
        return []
    if isinstance(node, list):
        if inside and (found := [u for x in node if (u := photo_of(x))]):
            return found
        children = [("", x) for x in node]
    elif isinstance(node, dict):
        children = [(k, x) for k, x in node.items() if not _NOT_OURS.search(str(k))]
    else:
        return []
    for key, x in children:
        if found := gallery(x, inside or key in ("buyerItem", "item", "galleryInfo"), depth + 1):
            return found
    return []
