"""Личные настройки пользователя отдельно для Авито и для Дрома.

Хранятся в users.site_prefs (JSON): {"avito": {...}, "drom": {...}}. Всё, что не задано, берётся по умолчанию.
У каждого отслеживания можно переопределить фильтр шлака (searches.junk), иначе действует профиль площадки.
"""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

from .analysis import junk as J
from .config import Settings
from .db.models import Search, User

SITES = ("avito", "drom")
MAX_AGES = [3, 6, 24, 72, 168]          # часов: насколько свежим должно быть объявление
DROPS = [0, 3, 5, 10, 20]               # % снижения цены, о котором сообщать (0 — не сообщать)
AUTO_CATS = {"avtomobili", "mototsikly_i_mototehnika"}


def defaults(site: str, settings: Settings, user: User | None = None) -> dict:
    return {
        "junk": sorted(J.preset(site, J.DEFAULT_LEVEL)),
        "city": None,                                   # Авито: slug города; Дром: код региона
        "interval": max(settings.DEFAULT_INTERVAL, settings.MIN_INTERVAL),
        "max_age": settings.MAX_ITEM_AGE_HOURS if site == "avito" else max(settings.MAX_ITEM_AGE_HOURS, 48),
        "drop": 3 if (user is None or user.notify_price_drop) else 0,
        "silent": False,
        "stop": "",
    }


def _stored(user: User | None) -> dict:
    if user is None or not getattr(user, "site_prefs", ""):
        return {}
    try:
        data = json.loads(user.site_prefs)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def site_prefs(user: User | None, site: str, settings: Settings) -> dict:
    site = site if site in SITES else "avito"
    merged = defaults(site, settings, user)
    own = _stored(user).get(site)
    if isinstance(own, dict):
        merged.update({k: v for k, v in own.items() if k in merged})
    return merged


def with_pref(user: User, site: str, key: str, value) -> str:
    """Новый JSON site_prefs, где у площадки site изменено одно значение."""
    data = _stored(user)
    data.setdefault(site, {})[key] = value
    return json.dumps(data, ensure_ascii=False)


# --------------------------------------------------------------- фильтр шлака для отслеживания

def parse_rules(raw: str | None) -> set[str] | None:
    """None — наследовать от профиля площадки; set() — фильтр выключен."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return {k for k in data if k in J.RULES} if isinstance(data, list) else None


def dump_rules(rules: set[str] | None) -> str:
    return "" if rules is None else json.dumps(sorted(rules))


def search_rules(search: Search, user: User | None, settings: Settings) -> set[str]:
    own = parse_rules(search.junk)
    if own is not None:
        return own
    return set(site_prefs(user, search.site or "avito", settings)["junk"])


def search_query(search: Search) -> str:
    """Что пользователь ищет: запрос мастера или параметр q из ссылки."""
    try:
        spec = json.loads(search.spec) if search.spec else {}
    except ValueError:
        spec = {}
    if isinstance(spec, dict) and spec.get("query"):
        return str(spec["query"])
    try:
        return parse_qs(urlparse(search.url).query).get("q", [""])[0]
    except ValueError:
        return ""


def search_is_auto(search: Search) -> bool:
    if (search.site or "avito") == "drom":
        return True
    try:
        spec = json.loads(search.spec) if search.spec else {}
    except ValueError:
        spec = {}
    if isinstance(spec, dict) and spec.get("cat") in AUTO_CATS:
        return True
    path = urlparse(search.url or "").path
    return any(f"/{c}" in path for c in AUTO_CATS)


def junk_label(search: Search, user: User | None, settings: Settings) -> str:
    own = parse_rules(search.junk)
    site = search.site or "avito"
    rules = own if own is not None else set(site_prefs(user, site, settings)["junk"])
    level = J.LEVEL_TITLES[J.level_of(site, rules)]
    return f"{level}" + ("" if own is not None else " (как в профиле)")
