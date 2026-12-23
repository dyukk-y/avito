"""Проверка всего, что присылает приложение: в базу и в адреса сайтов попадает только разрешённое."""
from __future__ import annotations

import re
from typing import Any

from .. import prefs as P
from .. import sites
from ..analysis import junk as J
from ..analysis.cars import DRIVE, FUEL, GEARBOX
from ..avito import urls as av
from ..bot import wizard_logic as W
from ..drom import urls as dr
from ..monitor.filters import parse_words

MAX_PRICE = 10**10
SLUG = re.compile(r"[a-z0-9_-]{1,80}")


class Bad(Exception):
    """Текст для пользователя: что исправить."""


def text(v: Any, limit: int, name: str = "Текст") -> str:
    if v is None:
        return ""
    if not isinstance(v, str):
        raise Bad(f"{name}: нужен текст")
    return " ".join(v.replace("\x00", "").split())[:limit]


def number(v: Any, lo: int, hi: int, name: str = "Число") -> int | None:
    """Целое в пределах; пусто — None."""
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, int):
        raise Bad(f"{name}: нужно число")
    if not lo <= v <= hi:
        raise Bad(f"{name}: допустимо от {lo} до {hi}")
    return v


def flag(v: Any) -> bool:
    if not isinstance(v, bool):
        raise Bad("Нужно да или нет")
    return v


def choice(v: Any, allowed, name: str = "Значение") -> Any:
    try:
        ok = v in allowed
    except TypeError:
        ok = False
    if not ok:
        raise Bad(f"{name}: такого варианта нет")
    return v


def picked(v: Any, allowed) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 60:
        raise Bad("Нужен список вариантов")
    return [k for k in dict.fromkeys(x for x in v if isinstance(x, str)) if k in allowed]


def words(v: Any) -> str:
    from ..actions import join_words
    return join_words(parse_words(text(v, 2000, "Слова")))


def price_range(d: dict) -> tuple[int | None, int | None]:
    lo = number(d.get("pmin"), 0, MAX_PRICE, "Цена от") or None
    hi = number(d.get("pmax"), 0, MAX_PRICE, "Цена до") or None
    return (hi, lo) if lo and hi and lo > hi else (lo, hi)


def clean_draft(raw: Any, min_interval: int, old: dict | None = None) -> dict:
    """Черновик из приложения → черновик мастера. old — прежний черновик, если правят готовое отслеживание."""
    if not isinstance(raw, dict):
        raise Bad("Не понял отслеживание")
    old = old or {}
    site = choice(raw.get("site") or "avito", P.SITES, "Площадка")
    d: dict = {"site": site}
    d["pmin"], d["pmax"] = price_range(raw)
    d["interval"] = max(min_interval, number(raw.get("interval"), 60, 86400, "Интервал") or 300)
    d["silent"], d["loud_good"] = flag(raw.get("silent", False)), flag(raw.get("loud_good", False))
    d["below"] = number(raw.get("below"), 0, 60, "Дешевле рынка") or 0
    d["min_score"] = number(raw.get("min_score"), 0, 100, "Оценка") or 0
    d["include"], d["own_stop"] = words(raw.get("include")), words(raw.get("own_stop"))
    d["stop"] = picked(raw.get("stop"), W.STOP_PRESETS)
    d["car"] = clean_car(raw.get("car"))
    if raw.get("junk"):
        d["junk"] = choice(raw["junk"], (*J.LEVELS, "custom"), "Фильтр шлака")
        if d["junk"] == "custom":
            d["junk_rules"] = picked(raw.get("junk_rules"), J.RULES)
    if name := text(raw.get("name"), 60, "Название"):
        d["name"] = name

    if raw.get("manual_url"):
        url = str(raw["manual_url"])[:2000]
        if sites.classify(url) != (site, "search"):
            raise Bad("Это не ссылка на выдачу Авито или Дрома")
        d["manual_url"] = url if url == old.get("manual_url") else sites.normalize_search(site, url)
        return d

    if site == "drom":
        brand = raw.get("brand") or ""
        if brand:
            d["brand"] = choice(brand, dr.BRAND_BY_SLUG, "Марка")
            d["brand_name"] = dr.BRAND_BY_SLUG[brand]
        model = text(raw.get("model_name"), 40, "Модель")
        if brand and model:
            same = (brand, model) == (old.get("brand"), old.get("model_name") or old.get("fallback_model"))
            if same and old.get("fallback_model"):       # такой страницы на Дроме нет — ищем по марке и названию, как и раньше
                d["model_name"] = old["fallback_model"]
                d = W.add_fallback(d)
            elif same:
                d.update(model=old.get("model", ""), model_name=model)
            else:
                W.set_model(d, brand, model)
        d["region"] = number(raw.get("region"), 0, 999, "Регион") or None
        if d["region"] and d["region"] not in dr.REGION_BY_CODE:
            raise Bad("Такого региона на Дроме нет")
        return d

    d["cat"] = choice(raw.get("cat") or "", av.CATEGORY_TITLE, "Категория")
    d["query"] = text(raw.get("query"), 100, "Запрос")
    city = raw.get("city") or av.ALL_RUSSIA
    if not isinstance(city, str) or not SLUG.fullmatch(city):
        raise Bad("Не понял город")
    d["city"] = city
    for key in ("delivery", "private", "title_only", "exact"):
        if raw.get(key):
            d[key] = True
    if not d["query"] and not d["cat"]:
        raise Bad("Напишите, что ищем, или выберите категорию")
    return d


def clean_car(raw: Any) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise Bad("Не понял параметры машины")
    lo = number(raw.get("year_min"), 1950, 2100, "Год от")
    hi = number(raw.get("year_max"), 1950, 2100, "Год до")
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    out: dict = {"year_min": lo, "year_max": hi, "mileage_max": number(raw.get("mileage_max"), 0, 2_000_000, "Пробег"),
                 "gearbox": picked(raw.get("gearbox"), GEARBOX), "fuel": picked(raw.get("fuel"), FUEL),
                 "drive": picked(raw.get("drive"), DRIVE), "no_damaged": raw.get("no_damaged") is True}
    return {k: v for k, v in out.items() if v}
