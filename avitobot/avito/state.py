"""Данные, которые Авито кладёт в страницу рядом с вёрсткой (JSON для собственных скриптов).

Вёрстка меняется чаще, чем данные, поэтому это запасной способ прочитать выдачу и основной — достать все фото.
Устройство данных тоже может поменяться, так что ничего не ищем по точному пути: только по характерным полям.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from html import unescape
from urllib.parse import unquote

_WINDOW = re.compile(r"""window\.__(?:initialData|preloadedState)__\s*=\s*("(?:[^"\\]|\\.)*")|"""
                     r"""__staticRouterHydrationData\s*=\s*JSON\.parse\(("(?:[^"\\]|\\.)*")\)""")
_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.S | re.I)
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


def blobs(html: str) -> Iterator[object]:
    """Все наборы данных страницы по очереди."""
    for m in _WINDOW.finditer(html):
        try:
            inner = json.loads(m.group(1) or m.group(2))
        except ValueError:
            continue
        if isinstance(inner, str) and (data := _load(inner)) is not None:
            yield data
    for m in _SCRIPT.finditer(html):
        if _JSON_TYPE.search(m.group(1)) and (data := _load(unescape(m.group(2))) or _load(m.group(2))) is not None:
            yield data


# --------------------------------------------------------------- выдача

def _is_offer(x) -> bool:
    return (isinstance(x, dict) and str(x.get("id") or "").isdigit() and isinstance(x.get("title"), str)
            and isinstance(x.get("urlPath") or x.get("url"), str))


def offers(html: str) -> list[dict]:
    """Объявления основной выдачи — без блоков «похожие» и «из других городов»."""
    best: list[dict] = []
    for data in blobs(html):
        stack, seen = [data], 0
        while stack and seen < MAX_NODES:
            node = stack.pop()
            seen += 1
            if isinstance(node, dict):
                stack += [x for k, x in node.items() if isinstance(x, (dict, list)) and not _FOREIGN.search(str(k))]
            elif isinstance(node, list):
                found = [x for x in node if _is_offer(x)]
                if len(found) > len(best):
                    best = found
                elif not found:
                    stack += [x for x in node if isinstance(x, (dict, list))]
    return best


def offer_price(x: dict) -> int | None:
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
