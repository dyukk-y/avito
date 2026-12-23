"""Логика мастера создания отслеживания: черновик → ссылка, фильтры, описание. Без Telegram — легко тестировать."""
from __future__ import annotations

import json
from html import escape

from ..analysis.cars import DRIVE, FUEL, GEARBOX
from ..analysis.questions import fmt_price
from ..avito import urls as av
from ..drom import models as dm
from ..drom import urls as dr
from ..money import short_money

# Готовые наборы стоп-слов — на случай, когда 🧹 фильтр шлака выключен или его правило отключено
STOP_PRESETS: dict[str, tuple[str, str]] = {
    "copies": ("🚫 Без копий и реплик", "копия, реплика, люкс копия, lux copy, 1:1"),
    "broken": ("🚫 Без неисправных", "на запчасти, не работает, неисправен, не включается, разбит, под ремонт"),
    "shops": ("🚫 Без магазинов и опта", "оптом, опт от, большой выбор, наш магазин, интернет-магазин"),
    "swap": ("🚫 Без «только обмен»", "только обмен, только на обмен"),
}
# Правило фильтра шлака, которое делает то же самое точнее: включено — набор стоп-слов не нужен
PRESET_RULE = {"copies": "copy", "broken": "broken", "shops": "shops", "swap": "swap"}
# Слова наборов из прошлых версий: при сохранении заменяются на актуальные
_OLD_PRESET_WORDS = {"реплик", "неисправ", "магазин", "в наличии все", "обмен на"}

AVITO_PRICES = [5_000, 10_000, 20_000, 30_000, 50_000, 100_000, 200_000, 500_000]
DROM_PRICES = [300_000, 500_000, 700_000, 1_000_000, 1_500_000, 2_000_000, 3_000_000, 5_000_000]
YEARS = [2005, 2010, 2013, 2015, 2018, 2020, 2022, 2024]
MILEAGES = [0, 50_000, 100_000, 150_000, 200_000]
INTERVALS = [120, 180, 300, 600, 900, 1800, 3600]

AVITO_STEPS = ["site", "cat", "query", "city", "price", "extras", "confirm"]
AVITO_CAR_STEPS = ["site", "cat", "query", "city", "price", "year", "car", "extras", "confirm"]
DROM_STEPS = ["site", "brand", "model", "city", "price", "year", "car", "confirm"]
MANUAL_STEPS = ["price", "extras", "confirm"]
MANUAL_DROM_STEPS = ["price", "car", "confirm"]

STEP_TITLES = {
    "site": "Площадка", "cat": "Категория", "query": "Что ищем", "city": "Город", "price": "Цена",
    "extras": "Доп. фильтры", "car": "Параметры авто", "brand": "Марка", "model": "Модель", "year": "Год выпуска",
    "confirm": "Проверка и запуск",
}


def new_draft(interval: int) -> dict:
    return {"site": "", "interval": interval, "stop": [], "car": {}, "silent": False, "below": 0}


def steps(d: dict) -> list[str]:
    if d.get("manual_url"):
        return MANUAL_DROM_STEPS if d.get("site") == "drom" else MANUAL_STEPS
    if d.get("site") == "drom":
        return DROM_STEPS
    if d.get("cat") in {"avtomobili", "mototsikly_i_mototehnika"}:
        return AVITO_CAR_STEPS
    return AVITO_STEPS


def next_step(d: dict, current: str) -> str:
    seq = steps(d)
    if current not in seq:
        return seq[0]
    return seq[min(seq.index(current) + 1, len(seq) - 1)]


def prev_step(d: dict, current: str) -> str | None:
    seq = steps(d)
    if current not in seq or seq.index(current) == 0:
        return None
    return seq[seq.index(current) - 1]


# ------------------------------------------------------------------ результат

def build_url(d: dict) -> str:
    if d.get("manual_url"):
        return d["manual_url"]
    if d.get("site") == "drom":
        car = d.get("car", {})
        return dr.build_search_url(brand=d.get("brand", ""), model=d.get("model", ""), region=d.get("region"),
                                   price_min=d.get("pmin"), price_max=d.get("pmax"),
                                   year_min=car.get("year_min"), year_max=car.get("year_max"))
    return av.build_search_url(city=d.get("city") or av.ALL_RUSSIA, category=d.get("cat", ""),
                               query=d.get("query", ""), price_min=d.get("pmin"), price_max=d.get("pmax"),
                               delivery=d.get("delivery", False), private=d.get("private", False),
                               title_only=d.get("title_only", False))


def exclude_words(d: dict) -> str:
    from ..monitor.filters import parse_words
    words = [w for key in d.get("stop", []) if key in STOP_PRESETS for w in parse_words(STOP_PRESETS[key][1])]
    words += parse_words(d.get("own_stop") or "")
    return ", ".join(dict.fromkeys(words))[:500]


def split_exclude(raw: str, stop: list[str]) -> str:
    """Свои стоп-слова отслеживания — без тех, что пришли из готовых наборов."""
    from ..monitor.filters import parse_words
    preset = {w.strip() for k in STOP_PRESETS for w in STOP_PRESETS[k][1].split(",") if k in stop}
    if stop:
        preset |= _OLD_PRESET_WORDS
    return ", ".join(w for w in parse_words(raw) if w not in preset)


def visible_presets(d: dict, rules: set[str]) -> list[str]:
    """Наборы, которые ещё не покрыты фильтром шлака (или уже включены пользователем)."""
    return [k for k in STOP_PRESETS if PRESET_RULE[k] not in rules or k in d.get("stop", [])]


def set_model(d: dict, brand: str, text: str) -> None:
    """Модель из текста: «камри» → Camry/camry; незнакомая — транслитом (не найдётся — поищем по названию)."""
    found = dm.find_model(text, brand)
    if found:
        d["model"], d["model_name"] = found[1], found[2]
    else:
        d["model"], d["model_name"] = dr.slugify(text), text.strip().title()[:40]


def add_fallback(d: dict) -> dict:
    """Такой модели нет в адресах Дрома: ищем по марке, а модель — по названию. Нужные слова пользователя остаются."""
    from ..monitor.filters import parse_words
    model = (d.get("model_name") or "").lower()
    own = parse_words(d.get("include"))
    return {**d, "model": "", "fallback_model": d.get("model_name", ""),
            "include": ", ".join(f"{model} + {w}" for w in own) if own else model}


def drop_fallback(d: dict) -> None:
    """Марку или модель меняют — фильтр по названию прежней модели больше не нужен, слова пользователя остаются."""
    from ..monitor.filters import parse_words
    model = " ".join((d.pop("fallback_model", None) or "").lower().replace("ё", "е").split())
    if model:
        words = [w for w in parse_words(d.get("include")) if w != model]
        d["include"] = ", ".join(w.removeprefix(f"{model} + ") for w in words)


def car_filters(d: dict) -> dict:
    car = {k: v for k, v in (d.get("car") or {}).items() if v not in (None, [], 0, False, "")}
    return car


def auto_name(spec: dict, name: str) -> bool:
    """Название придумал бот, а не человек: при смене цены или города его надо обновлять."""
    bare = {k: v for k, v in spec.items() if k != "name"}
    old = [f"до {bare['pmax'] // 1000} тыс", f"до {bare['pmax'] / 1e6:.1f}".rstrip("0").rstrip(".") + " млн"] if bare.get("pmax") else []
    auto = default_name(bare)
    return name in {auto, *(auto.replace(f"до {short_money(bare['pmax'])}", x) for x in old)}


def default_name(d: dict) -> str:
    if d.get("name"):
        return d["name"]
    if d.get("manual_url"):
        from .. import sites
        return sites.suggest_name(d.get("site", "avito"), d["manual_url"])
    if d.get("site") == "drom":
        brand = d.get("brand_name") or "Все авто"
        model = d.get("model_name", "")
        parts = [f"{brand} {model}".strip()]
        if d.get("pmax"):
            parts.append(f"до {short_money(d['pmax'])}")
        if d.get("region"):
            parts.append(dr.REGION_BY_CODE.get(d["region"], f"регион {d['region']}"))
        return " · ".join(parts)[:60]
    parts = []
    if d.get("query"):
        parts.append(d["query"][:30])
    elif d.get("cat"):
        parts.append(av.CATEGORY_TITLE.get(d["cat"], d["cat"]).split(" ", 1)[-1])
    else:
        parts.append("Всё подряд")
    if d.get("pmax"):
        parts.append(f"до {short_money(d['pmax'])}")
    parts.append(av.city_title(d.get("city") or av.ALL_RUSSIA))
    return " · ".join(parts)[:60]


def price_label(pmin: int | None, pmax: int | None) -> str:
    if pmin and pmax:
        return f"{fmt_price(pmin)} – {fmt_price(pmax)} ₽"
    if pmin:
        return f"от {fmt_price(pmin)} ₽"
    if pmax:
        return f"до {fmt_price(pmax)} ₽"
    return "любая"


def interval_label(sec: int) -> str:
    return f"{sec // 3600} ч" if sec >= 3600 else f"{sec // 60} мин"


def car_label(car: dict) -> str:
    parts = []
    if car.get("year_min") or car.get("year_max"):
        if car.get("year_min") and car.get("year_max"):
            parts.append(f"{car['year_min']}–{car['year_max']} г.")
        elif car.get("year_min"):
            parts.append(f"от {car['year_min']} г.")
        else:
            parts.append(f"до {car['year_max']} г.")
    if car.get("mileage_max"):
        parts.append(f"пробег до {short_money(car['mileage_max'])} км")
    for key, table in (("gearbox", GEARBOX), ("fuel", FUEL), ("drive", DRIVE)):
        if car.get(key):
            parts.append("/".join(table[k][0].lower() for k in car[key] if k in table))
    if car.get("no_damaged"):
        parts.append("без битых")
    return ", ".join(parts) or "любые"


def summary(d: dict, with_url: bool = False, with_site: bool = True) -> str:
    """Что уже выбрано — показывается на каждом шаге."""
    site = d.get("site")
    lines = []
    if site and with_site:
        lines.append(f"{'🚗' if site == 'drom' else '🟢'} Площадка: <b>{'Дром' if site == 'drom' else 'Авито'}</b>")
    if d.get("manual_url"):
        lines.append("🔗 Своя ссылка")
    elif site == "avito":
        if "cat" in d:
            lines.append(f"📂 Категория: <b>{escape(av.CATEGORY_TITLE.get(d['cat'], d['cat']))}</b>")
        if "query" in d:
            lines.append(f"🔤 Запрос: <b>{escape(d['query']) or 'без запроса'}</b>")
        if "city" in d:
            lines.append(f"📍 Город: <b>{escape(av.city_title(d['city']))}</b>")
    elif site == "drom":
        if "brand" in d:
            lines.append(f"🏷 Марка: <b>{escape(d.get('brand_name') or 'любая')}</b>")
        if "model" in d:
            lines.append(f"🚘 Модель: <b>{escape(d.get('model_name') or 'любая')}</b>")
        if "region" in d:
            region = dr.REGION_BY_CODE.get(d["region"], f"регион {d['region']}") if d["region"] else "Вся Россия"
            lines.append(f"📍 Регион: <b>{escape(region)}</b>")
    if "pmin" in d or "pmax" in d:
        lines.append(f"💰 Цена: <b>{price_label(d.get('pmin'), d.get('pmax'))}</b>")
    extras = []
    if d.get("delivery"):
        extras.append("с Авито Доставкой")
    if d.get("private"):
        extras.append("только частные")
    if d.get("title_only"):
        extras.append("поиск в названиях")
    if d.get("exact"):
        extras.append("только эта версия")
    extras.extend(STOP_PRESETS[k][0].replace("🚫 ", "").lower() for k in d.get("stop", []) if k in STOP_PRESETS)
    if d.get("below"):
        extras.append(f"дешевле рынка на {d['below']}%+")
    if extras:
        lines.append(f"🧩 Доп.: {escape(', '.join(extras))}")
    if d.get("include") and not d.get("fallback_model"):
        lines.append(f"✅ Нужные слова: {escape(d['include'][:150])}")
    if d.get("own_stop"):
        lines.append(f"🚫 Стоп-слова: {escape(d['own_stop'][:150])}")
    if d.get("car") and car_filters(d):
        lines.append(f"⚙️ Авто: {escape(car_label(d['car']))}")
    if d.get("_seen_confirm") or with_url:
        lines.append(f"⏱ Проверка: каждые <b>{interval_label(d.get('interval', 300))}</b>"
                     + ((" · 🔔 звук только у выгодных" if d.get("loud_good") else " · 🔕 без звука") if d.get("silent") else ""))
    if with_url:
        lines.append(f"🏷 Название: <b>{escape(default_name(d))}</b>")
        lines.append(f"\n🔗 <code>{escape(build_url(d))}</code>")
    return "\n".join(lines)


def to_json(d: dict) -> str:
    # слова, правила шлака и порог оценки хранятся в самом отслеживании — в черновике были бы их устаревшие копии
    skip = {"edit_id", "name", "msg_id", "step", "include", "own_stop", "junk", "junk_rules", "min_score"}
    clean = {k: v for k, v in d.items() if not k.startswith("_") and k not in skip}
    return json.dumps(clean, ensure_ascii=False)


def from_json(raw: str) -> dict:
    try:
        d = json.loads(raw) if raw else {}
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def parse_year_range(text: str) -> tuple[int | None, int | None]:
    import re
    nums = [int(n) for n in re.findall(r"(?:19|20)\d{2}", text)]
    t = text.lower()
    if not nums:
        raise ValueError(text)
    if len(nums) >= 2:
        return min(nums[:2]), max(nums[:2])
    if t.strip().startswith("до"):
        return None, nums[0]
    return nums[0], None
