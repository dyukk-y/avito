"""Что о продавце и спросе рассказывает сам сайт: просмотры, давно ли профиль, как быстро отвечает."""
from __future__ import annotations

import re
from datetime import date

from ..avito.parser import Listing

_MONTH = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")


def profile_months(since: str, today: date | None = None) -> int | None:
    """Сколько месяцев профилю продавца. «2015 года» — месяц неизвестен, считаем с середины года."""
    m = re.search(r"(?:19|20)\d\d", since)
    if not m:
        return None
    today = today or date.today()
    month = next((i for i, x in enumerate(_MONTH, 1) if since.lower().startswith(x)), 6)
    return max(0, (today.year - int(m[0])) * 12 + today.month - month)


def new_profile(l: Listing, today: date | None = None) -> bool:
    """Профиль завели только что: месяц известен точно, отзывов ещё нет."""
    months = profile_months(l.seller_since, today)
    return months is not None and months <= 2 and not l.seller_since.endswith("года") and not l.seller_rating


def seller_facts(l: Listing) -> list[str]:
    site = "Дроме" if l.site == "drom" else "Авито"
    out = [f"на {site} с {l.seller_since}"] if l.seller_since else []
    return [*out, l.seller_reply[0].lower() + l.seller_reply[1:]] if l.seller_reply else out


def times(n: int) -> str:
    return "раза" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "раз"


def views_text(l: Listing) -> str:
    """«смотрели 240 раз, сегодня 12»"""
    if l.views is None:
        return ""
    total = f"{l.views:,}".replace(",", " ")
    return f"смотрели {total} {times(l.views)}" + (f", сегодня {l.views_today}" if l.views_today and l.views_today < l.views else "")
