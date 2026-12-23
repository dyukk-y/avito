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
        "junk": J.DEFAULT_LEVEL,                        # уровень или свой список правил
        "city": None,                                   # Авито: slug города; Дром: код региона
        "interval": max(settings.DEFAULT_INTERVAL, settings.MIN_INTERVAL),
        "max_age": settings.MAX_ITEM_AGE_HOURS if site == "avito" else max(settings.MAX_ITEM_AGE_HOURS, 48),
        "drop": 3 if (user is None or user.notify_price_drop) else 0,
        "silent": False,
        "loud_good": False,                             # …но выгодные — со звуком
        "stop": "",
        "deep": True,                                   # 🔬 открывать объявление и проверять полный текст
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
    merged["junk"] = sorted(resolve_rules(site, merged["junk"]))
    return merged


def resolve_rules(site: str, value) -> set[str]:
    """Уровень («strict») или список правил → набор правил. Список, совпадающий с уровнем прошлой версии,
    считается этим уровнем — тогда новые правила подключаются сами."""
    if isinstance(value, str):
        return J.preset(site, value if value in J.LEVELS else J.DEFAULT_LEVEL)
    rules = {k for k in (value or []) if k in J.RULES}
    for level, old in J.LEGACY_PRESETS.get(site, {}).items():
        if rules == old:
            return J.preset(site, level)
    return rules


def pack_rules(site: str, rules: set[str]) -> str | list[str]:
    """Что хранить: название уровня, если набор с ним совпадает, иначе сам список."""
    level = J.level_of(site, rules)
    return level if level in J.LEVELS else sorted(rules)


def with_pref(user: User, site: str, key: str, value) -> str:
    """Новый JSON site_prefs, где у площадки site изменено одно значение."""
    data = _stored(user)
    data.setdefault(site, {})[key] = value
    return json.dumps(data, ensure_ascii=False)


# --------------------------------------------------------------- звук уведомлений

SOUNDS = {"all": "🔔 Со звуком", "good": "🔔 Звук у выгодных", "none": "🔕 Без звука"}


def sound_of(silent: bool, loud_good: bool) -> str:
    return "all" if not silent else ("good" if loud_good else "none")


def sound_fields(key: str) -> dict[str, bool]:
    return {"silent": key != "all", "loud_good": key == "good"}


def next_sound(silent: bool, loud_good: bool) -> str:
    keys = list(SOUNDS)
    return keys[(keys.index(sound_of(silent, loud_good)) + 1) % len(keys)]


def is_muted(silent: bool, loud_good: bool, good: bool) -> bool:
    return bool(silent and not (loud_good and good))


# --------------------------------------------------------------- фильтр шлака для отслеживания

def parse_rules(raw: str | None, site: str = "avito") -> set[str] | None:
    """None — наследовать от профиля площадки; set() — фильтр выключен."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return resolve_rules(site, data) if isinstance(data, (list, str)) else None


def dump_rules(rules: set[str] | None, site: str = "avito") -> str:
    return "" if rules is None else json.dumps(pack_rules(site, rules))


def own_rules(search: Search) -> set[str] | None:
    """Собственный набор правил отслеживания или None — как в профиле площадки."""
    return parse_rules(search.junk, search.site or "avito")


def search_spec(search: Search) -> dict:
    try:
        spec = json.loads(search.spec) if search.spec else {}
    except ValueError:
        return {}
    return spec if isinstance(spec, dict) else {}


def search_rules(search: Search, user: User | None, settings: Settings) -> set[str]:
    own = own_rules(search)
    rules = own if own is not None else set(site_prefs(user, search.site or "avito", settings)["junk"])
    if search_spec(search).get("exact"):         # «📐 Только эта версия» из мастера
        rules = rules | {"variant"}
    return rules


def search_query(search: Search) -> str:
    """Что пользователь ищет: запрос мастера или параметр q из ссылки."""
    spec = search_spec(search)
    if spec.get("query"):
        return str(spec["query"])
    try:
        return parse_qs(urlparse(search.url).query).get("q", [""])[0]
    except ValueError:
        return ""


def search_is_auto(search: Search) -> bool:
    if (search.site or "avito") == "drom":
        return True
    if search_spec(search).get("cat") in AUTO_CATS:
        return True
    path = urlparse(search.url or "").path
    return any(f"/{c}" in path for c in AUTO_CATS)


def junk_label(search: Search, user: User | None, settings: Settings) -> str:
    own = own_rules(search)
    site = search.site or "avito"
    rules = own if own is not None else set(site_prefs(user, site, settings)["junk"])
    level = J.LEVEL_TITLES[J.level_of(site, rules)]
    return f"{level}" + ("" if own is not None else " (как в профиле)")
