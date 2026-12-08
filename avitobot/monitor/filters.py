"""Фильтры поиска: цена, обязательные и запрещённые слова."""
from __future__ import annotations

import re

from ..avito.parser import Listing


def norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def parse_words(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [norm(w).strip() for w in re.split(r"[,;\n]", raw) if w.strip()]


def parse_price_range(raw: str) -> tuple[int | None, int | None]:
    """«5000-20000», «от 5000», «до 20 000», «5к-20к», «-» (сброс)."""
    text = norm(raw).replace(" ", "").replace("₽", "").replace("руб", "")
    if text in {"-", "0", "нет", "сброс", "любая"}:
        return None, None

    def num(s: str) -> int | None:
        s = s.strip()
        if not s:
            return None
        mult = 1
        if s.endswith(("к", "k", "т", "тыс")):
            s = s.rstrip("кkтыс")
            mult = 1000
        elif s.endswith(("м", "m", "млн")):
            s = s.rstrip("мmлн")
            mult = 1_000_000
        s = s.replace(",", ".")
        try:
            return int(float(s) * mult)
        except ValueError:
            raise ValueError(raw) from None

    if text.startswith("от") and "до" in text:
        a, b = text[2:].split("до", 1)
        lo, hi = num(a), num(b)
    elif text.startswith("от"):
        lo, hi = num(text[2:]), None
    elif text.startswith("до"):
        lo, hi = None, num(text[2:])
    elif "-" in text or "–" in text:
        a, b = re.split(r"[-–]", text, maxsplit=1)
        lo, hi = num(a), num(b)
    else:
        lo, hi = None, num(text)
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    return lo, hi


def passes(listing: Listing, min_price: int | None, max_price: int | None,
           include: list[str], exclude: list[str]) -> tuple[bool, str]:
    """(подходит?, причина отсева)."""
    if min_price is not None and (listing.price is None or listing.price < min_price):
        return False, "цена ниже диапазона"
    if max_price is not None and listing.price is not None and listing.price > max_price:
        return False, "цена выше диапазона"
    text = norm(f"{listing.title} {listing.description}")
    if include and not any(w in text for w in include):
        return False, "нет нужных слов"
    for w in exclude:
        if w in text:
            return False, f"стоп-слово «{w}»"
    return True, ""
