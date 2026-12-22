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
