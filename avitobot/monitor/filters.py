"""Фильтры отслеживания: цена, нужные слова и стоп-слова.

Язык слов простой, но сильный (одинаковый для нужных слов и стоп-слов):
  скол                 — слово и его формы: «скол», «сколы», «сколов»
  "про"                — в кавычках: только ровно это слово
  iphone 13            — фраза целиком (iPhone13 и «iphone 13» — одно и то же)
  13 + 256             — должно встретиться и то, и другое
Стоп-слова понимают отрицание: при стоп-слове «скол» объявление «без сколов» придёт.
"""
from __future__ import annotations

import re
from functools import lru_cache

from ..analysis.lang import affirmed, norm
from ..avito.parser import Listing
from ..money import parse_range as parse_price_range  # noqa: F401 — один разбор цен на весь бот

_UNITS = {"гб": "gb", "тб": "tb"}


def _norm_text(text: str) -> str:
    return re.sub(r"\b(гб|тб)\b", lambda m: _UNITS[m.group(1)], norm(text))


def parse_words(raw: str | None) -> list[str]:
    """Список условий: через запятую, точку с запятой или с новой строки."""
    if not raw:
        return []
    out: list[str] = []
    for w in re.split(r"[,;\n]", raw.replace("«", '"').replace("»", '"').replace("“", '"').replace("”", '"')):
        w = " ".join(w.lower().replace("ё", "е").split()).strip(" +")
        if w and w not in out:
            out.append(w)
    return out


@lru_cache(maxsize=4096)
def _term(term: str) -> re.Pattern:
    exact = len(term) > 1 and term[0] == term[-1] == '"'
    body = _norm_text(term.strip('"').strip())
    parts = [re.escape(p) for p in body.split()]
    if not parts:
        return re.compile(r"(?!)")
    last = body.split()[-1]
    left = r"(?<!\w)" if body[0].isalnum() else ""
    right = ""
    if last.isdigit():
        right = r"(?!\d)"
    elif last[-1].isalnum() and (exact or len(last) <= 3):      # короткие слова («usa», «бит») — только целиком
        right = r"(?!\w)"
    elif last[-1].isalpha() and len(last) >= 6 and re.search(r"[аеиоуыюяйь]$", last):
        parts[-1] = re.escape(last[:-1])                        # «витрина» → «витрины», «витринный»
    return re.compile(left + r"\s+".join(parts) + right)


def word_hit(condition: str, text: str, negation: bool = False) -> bool:
    """Выполнено ли условие («a + b» — оба слова). text — уже нормализованный."""
    terms = [t.strip() for t in condition.split("+") if t.strip()]
    if not terms:
        return False
    return all((affirmed(_term(t), text) if negation else _term(t).search(text)) for t in terms)


def passes(listing: Listing, min_price: int | None, max_price: int | None,
           include: list[str], exclude: list[str]) -> tuple[bool, str]:
    """(подходит?, причина отсева)."""
    if min_price is not None and (listing.price is None or listing.price < min_price):
        return False, "цена ниже диапазона"
    if max_price is not None and listing.price is not None and listing.price > max_price:
        return False, "цена выше диапазона"
    if not include and not exclude:
        return True, ""
    params = " ".join(f"{k} {v}" for k, v in listing.params.items())
    text = _norm_text(f"{listing.title}\n{listing.specs}\n{listing.description}\n{params}")
    if include and not any(word_hit(w, text) for w in include):
        return False, "нет нужных слов"
    for w in exclude:
        if word_hit(w, text, negation=True):
            return False, f"стоп-слово «{w}»"
    return True, ""
