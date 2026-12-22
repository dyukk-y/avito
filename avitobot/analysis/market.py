"""Рыночная цена по ПОХОЖИМ объявлениям, а не по всей выдаче.

В поиске «iphone» рядом лежат iPhone 7 и iPhone 15 Pro Max — общая медиана там ничего не значит, и «дешевле рынка
на 60%» было бы неправдой. Поэтому сравниваем с такими же: та же модель и версия (для машин — та же модель и близкий год).
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from .lang import VARIANTS, norm, words
from .price import PriceStats, compute_stats

MIN_SIMILAR = 5
_UNIT = r"(?:gb|гб|tb|тб|мм|см|кг|г|л|w|вт|hz|гц|mah|мач|м|шт|%|л\.?\s?с|тыс|км|руб\w*|мес\w*|лет|год\w*|дн\w*)"
_STORAGE_RE = re.compile(r"\b(32|64|128|256|512|1024|2048|[1248]\s*(?=tb|тб))\s*(gb|гб|tb|тб)?\b")
_YEAR_RE = re.compile(r"\b(19[6-9]\d|20[0-4]\d)\b")
_ENGINE_WORDS = {"at", "mt", "amt", "cvt", "акпп", "мкпп", "л", "лс", "wd", "г", "год", "км", "тыс", "продажа"}


@dataclass(frozen=True)
class Sample:
    title: str
    price: int
    item_id: str = ""


@dataclass(frozen=True)
class Signature:
    nums: frozenset[str]
    variants: frozenset[str]
    storage: str = ""

    @property
    def empty(self) -> bool:
        return not self.nums and not self.variants

    @property
    def model(self) -> tuple[frozenset[str], frozenset[str]]:
        return self.nums, self.variants


@lru_cache(maxsize=16384)
def signature(title: str) -> Signature:
    """Из названия — модель: «iPhone 13 Pro, 256 ГБ» → номера {13}, версия {pro}, память 256gb."""
    t = norm(title)
    t = re.sub(r"\b\d{1,2}\s*/\s*(\d{2,4})\b", r" \1 ", t)          # «8/128» — память, а не модель
    t = re.sub(r"(?<=\d)\+(?=[\s,.)]|$)", " plus ", t)               # «S21+» — версия, а «13 + чехол» — нет
    storage = ""
    m = _STORAGE_RE.search(t)
    if m:
        storage = m.group(1).strip() + ("tb" if (m.group(2) or "") in {"tb", "тб"} else "gb")
        t = _STORAGE_RE.sub(" ", t)
    t = re.sub(rf"\b\d+(?:[.,]\d+)?\s*{_UNIT}(?![a-zа-я])", " ", t)
    t = _YEAR_RE.sub(" ", t)
    nums = frozenset(re.findall(r"(?<![\d.,])\d{1,5}(?![\d.,]\d)", t))
    variants = frozenset(VARIANTS[w] for w in words(t) if w in VARIANTS and w != "+")
    return Signature(nums, variants, storage)


def _denoise(sig: Signature, common: frozenset[str]) -> Signature:
    nums = sig.nums & common
    return Signature(nums, sig.variants, sig.storage) if nums and nums != sig.nums else sig


@lru_cache(maxsize=16384)
def car_key(title: str) -> tuple[frozenset[str], int | None]:
    """«Toyota Land Cruiser Prado 2.7 AT, 2018» → ({toyota, land, cruiser, prado}, 2018)."""
    t = norm(title)
    ym = _YEAR_RE.search(t)
    head = t[:ym.start()] if ym and ym.start() > 3 else t
    head = re.sub(r"\d+[.,]\d+", " ", head.split(",")[0])
    return frozenset(w for w in words(head) if w not in _ENGINE_WORDS and w != "+"), int(ym.group(1)) if ym else None


@dataclass(frozen=True)
class Market:
    """Рыночная цена и то, по чему она посчитана."""
    stats: PriceStats
    basis: str          # «похожие» | «вся выдача»

    @property
    def similar(self) -> bool:
        return self.basis == "похожие"


def market_for(title: str, samples: Sequence[Sample], is_auto: bool = False, item_id: str = "") -> Market | None:
    """Рынок для конкретного объявления; None — сравнивать не с чем."""
    pool = [s for s in samples if s.price and (not item_id or s.item_id != item_id)]
    if len(pool) < MIN_SIMILAR:
        return None
    if is_auto:
        key, year = car_key(title)
        same = [(s, car_key(s.title)) for s in pool]
        same = [(s, k) for s, k in same if k[0] == key]
        if year:
            for spread in (0, 1, 2, 3):
                near = [s.price for s, k in same if k[1] and abs(k[1] - year) <= spread]
                stats = compute_stats(near, MIN_SIMILAR)
                if stats:
                    return Market(stats, "похожие")
            return None
        stats = compute_stats([s.price for s, _ in same], MIN_SIMILAR)
        return Market(stats, "похожие") if stats else None

    sig = signature(title)
    sigs = [(s, signature(s.title)) for s in pool]
    # «iPhone 13 128 ГБ, 2 сим, №7» — случайные числа модель не меняют: значимы те, что повторяются в выдаче
    seen = Counter(n for _, g in sigs for n in g.nums)
    common = frozenset(n for n, c in seen.items() if c >= MIN_SIMILAR)
    sig = _denoise(sig, common)
    sigs = [(s, _denoise(g, common)) for s, g in sigs]
    if not sig.empty:
        same_model = [(s, g) for s, g in sigs if g.model == sig.model]
        if sig.storage:
            stats = compute_stats([s.price for s, g in same_model if g.storage == sig.storage], MIN_SIMILAR)
            if stats:
                return Market(stats, "похожие")
        stats = compute_stats([s.price for s, _ in same_model], MIN_SIMILAR)
        if stats:
            return Market(stats, "похожие")
        # Похожих мало. Вся выдача годится, только если она однородная (почти все — одна модель)
        top = Counter(g.model for _, g in sigs).most_common(1)[0]
        if top[1] / len(sigs) < 0.6 or (top[0][0] and sig.nums and not top[0][0] & sig.nums):
            return None
    whole = compute_stats([s.price for s in pool])
    return Market(whole, "вся выдача") if whole else None
