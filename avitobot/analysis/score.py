"""🏅 Оценка объявления 0–100: насколько стоит бросить всё и писать продавцу.

50 — обычное предложение. Каждый плюс и минус объясним, поэтому рядом с числом всегда видно «за что».
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta

from ..avito.parser import Listing
from .cars import car_facts
from .facts import profile_months
from .lang import affirmed, rx
from .market import Market
from .text import Analysis, missing_info

ONE_OWNER = rx(r"\b(?:один|1|первый)\s+(?:хозяин|владел)", r"\bхозяин\s+один\b", r"владельцев\s*(?:по\s+птс)?\s*[:—-]?\s*1\b")
ORIGINAL_PTS = rx(r"\bптс\s*[:—-]?\s*оригинал", r"\bоригинал\w*\s+птс")


@dataclass
class Score:
    value: int
    plus: list[str] = field(default_factory=list)
    minus: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        if self.value >= 80:
            return "🏆 отличный вариант"
        if self.value >= 65:
            return "👍 хороший вариант"
        if self.value >= 45:
            return "🙂 обычный вариант"
        return "👎 слабый вариант"

    def line(self, n: int = 2) -> str:
        why = [f"+ {x}" for x in self.plus[:n]] + [f"− {x}" for x in self.minus[:max(1, n - 1)]]
        return f"{self.label} · {self.value}/100" + (f" ({'; '.join(why)})" if why else "")


def _rating(raw: str) -> float | None:
    m = re.search(r"[0-5](?:[.,]\d)?", raw or "")
    return float(m.group().replace(",", ".")) if m else None


def score_listing(l: Listing, a: Analysis, market: Market | None, age: timedelta | None = None,
                  this_year: int = 2026) -> Score:
    pts = 50.0
    plus: list[tuple[float, str]] = []
    minus: list[tuple[float, str]] = []

    def add(delta: float, why: str) -> None:
        nonlocal pts
        pts += delta
        (plus if delta > 0 else minus).append((abs(delta), why))

    if market and l.price:
        diff = round((l.price - market.stats.median) / market.stats.median * 100)
        weight = 1.0 if market.similar else 0.6
        if diff <= -60:
            add(-10, f"цена ниже похожих на {-diff}% — подозрительно")
        elif diff <= -5:
            add(min(32, -diff * 1.1) * weight, f"дешевле похожих на {-diff}%")
        elif diff >= 8:
            add(-min(28, diff * 0.7) * weight, f"дороже похожих на {diff}%")
    elif not l.price:
        add(-8, "цена не указана")

    if a.flags:
        add(-min(30, 11 * len(a.flags)), "есть тревожные признаки")
    label = l.seller_type.lower()
    if label.startswith(("частн", "собствен")):
        add(4, "частное лицо")
    elif label.startswith(("компания", "магазин", "дилер", "автосалон")):
        add(-6, "продаёт компания")
    r = _rating(l.seller_rating)
    if r is not None:
        if r >= 4.7:
            add(5, f"рейтинг продавца {l.seller_rating}")
        elif 0 < r < 4:
            add(-9, f"рейтинг продавца {l.seller_rating}")
    if (profile_months(l.seller_since) or 0) >= 36:
        add(2, f"продавец на сайте с {l.seller_since}")
    if not l.image_url:
        add(-12, "нет фото")
    if l.description and len(l.description) >= 200:
        add(4, "подробное описание")
    elif l.is_full and len(l.description) < 40:
        add(-6, "почти нет описания")
    if a.category == "auto":
        text = l.text_blob
        if affirmed(ONE_OWNER, text):
            add(5, "один владелец")
        if affirmed(ORIGINAL_PTS, text):
            add(3, "ПТС оригинал")
        f = car_facts(l)
        if f.year and f.mileage is not None and f.year < this_year:
            per_year = f.mileage / max(1, this_year - f.year)
            if f.mileage and per_year <= 12_000:
                add(5, "небольшой пробег")
            elif per_year >= 28_000:
                add(-6, "большой пробег для года")
    elif a.is_new:
        add(5, "новое")
    elif a.condition.startswith(("идеал", "отлич", "как нов")):
        add(4, f"состояние {a.condition}")
    if age is not None and age <= timedelta(minutes=30):
        add(4, "только что появилось")
    silent = len(missing_info(a))
    if l.is_full and silent >= 3:
        add(-4, "продавец многое не написал")
    if l.has_delivery:
        add(1, "есть Авито Доставка")

    order = lambda xs: [w for _, w in sorted(xs, key=lambda x: -x[0])]  # noqa: E731
    return Score(int(max(0, min(100, round(pts)))), order(plus), order(minus))
