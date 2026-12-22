"""Оценка цены относительно рынка (по истории объявлений конкретного поиска)."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

MIN_SAMPLES = 8


@dataclass
class PriceStats:
    count: int
    median: int
    low: int    # 25-й перцентиль
    high: int   # 75-й перцентиль

    def verdict(self, price: int | None) -> tuple[int | None, str]:
        """(разница в % от медианы, человекочитаемая оценка)."""
        if not price or not self.median:
            return None, ""
        diff = round((price - self.median) / self.median * 100)
        if diff <= -35:
            return diff, f"🔥 на {abs(diff)}% дешевле рынка"
        if diff <= -15:
            return diff, f"💚 на {abs(diff)}% ниже рынка"
        if diff < 15:
            return diff, "⚖️ рыночная цена"
        return diff, f"🔺 на {diff}% дороже рынка"


def _percentile(sorted_vals: list[int], q: float) -> int:
    if not sorted_vals:
        return 0
    k = (len(sorted_vals) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    return int(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo))


def compute_stats(prices: list[int], min_samples: int = MIN_SAMPLES) -> PriceStats | None:
    vals = sorted(p for p in prices if p and p > 0)
    if len(vals) < min_samples:
        return None
    # отбрасываем явные выбросы («1 ₽», «999 999 999 ₽»)
    q1, q3 = _percentile(vals, 0.25), _percentile(vals, 0.75)
    iqr = q3 - q1
    trimmed = [v for v in vals if q1 - 3 * iqr <= v <= q3 + 3 * iqr] or vals
    return PriceStats(len(trimmed), int(median(trimmed)), _percentile(trimmed, 0.25), _percentile(trimmed, 0.75))
