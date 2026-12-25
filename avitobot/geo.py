"""Города: понимает «Москва», «в москве», «мск», «питер», «Нижнем Новгороде» — и для Авито, и для Дрома."""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from .avito import urls as av
from .drom import urls as dr


@dataclass(frozen=True)
class City:
    title: str
    slug: str              # часть адреса на Авито
    region: int | None     # код региона на Дроме; 0 — вся Россия, None — Дром такой регион не знает
    start: int = 0
    end: int = 0


ALIASES: dict[str, str] = {
    "Москва": r"мск|msk", "Санкт-Петербург": r"спб|питер\w{0,2}|петербург\w?|спб\.?", "Екатеринбург": r"екб|екат",
    "Новосибирск": r"нск|новосиб", "Нижний Новгород": r"нижний|нино|нижнем", "Ростов-на-Дону": r"ростов\w?",
    "Московская обл.": r"московск\w+\s+обл\w*\.?|подмосковь\w*|мос\.?\s?обл\w*", "Челябинск": r"челяба|чел(?=\s*$)",
    "Ленинградская обл.": r"ленинградск\w+\s+обл\w*\.?|лен\.?\s?обл\w*", "Владивосток": r"владик\w?", "Красноярск": r"крск",
    "Вся Россия": r"(?:по\s+)?(?:всей|вся)\s+росси\w|по\s+росси\w|росси[яи]|вся\s+рф|по\s+рф",
}
# Эти названия — ещё и обычные слова или имена: верим, только если написано «в …» или это весь текст
_WEAK = {"Владимир", "Орёл", "Киров", "Иваново", "Псков", "Чита", "Волжский", "Королёв", "Жуковский", "Клин", "Чехов", "Видное", "Пушкино",
         "Дмитров", "Грозный", "Шахты", "Находка", "Салават", "Октябрьский", "Артём", "Муром", "Энгельс", "Миасс",
         "Новомосковск", "Сосновый Бор", "Минеральные Воды", "Майкоп", "Ковров"}
# А это ещё и марки вещей: «швейная машинка Подольск», «кинокамера Красногорск»
_BRAND = {"Подольск": "швейн", "Красногорск": "камер", "Выборг": "шкаф", "Калуга": "мотоблок"}


def _word(w: str) -> str:
    if w in {"на", "дону"}:
        return w
    if re.search(r"(ий|ый)$", w):
        return re.escape(w[:-2]) + r"\w{1,3}"
    if w.endswith(("ые", "ая")):
        return re.escape(w[:-2]) + r"\w{1,3}"
    if w.endswith(("ы", "и")) and len(w) > 4:
        return re.escape(w[:-1]) + r"(?:ы|и|ах|ам|ов)?"
    if w.endswith("ое"):
        return re.escape(w[:-2]) + r"(?:ое|ом|ого)"
    if re.search(r"[аяьо]$", w):
        return re.escape(w[:-1]) + r"(?:а|я|е|и|ы|у|ю|ь|о|ой|ей)"
    if re.search(r"[еиэ]$", w):
        return re.escape(w)
    return re.escape(w) + r"(?:а|е|у|ом)?"


@lru_cache(maxsize=1)
def titles() -> frozenset[str]:
    """Все города и области, которые бот знает по имени."""
    return frozenset({t for t in av._CITIES.values() if t != "Вся Россия"} | {n for n, _ in dr.REGIONS}
                     | {n for n, _ in av.POPULAR_CITIES} | set(dr.MORE_REGIONS))


@lru_cache(maxsize=1)
def _table() -> list[tuple[re.Pattern, str, bool]]:
    rows: list[tuple[int, re.Pattern, str, bool]] = []
    for t in titles() | set(ALIASES):
        variants = []
        if "обл" not in t and t != "Вся Россия":
            low = t.lower().replace("ё", "е")
            variants.append(r"[\s-]+".join(_word(w) for w in re.split(r"[\s-]+", low)))
        if t in ALIASES:
            variants.append(ALIASES[t])
        rx = re.compile(r"(?<![\w-])(?:(?P<pre>в|во|из|г\.?|город|по)\s+)?(?P<city>" + "|".join(variants) + r")(?![\w-])", re.I)
        rows.append((len(t), rx, t, t in _WEAK))
    rows.sort(key=lambda r: -r[0])             # «Нижний Новгород» раньше, чем «Новгород»
    return [(rx, t, weak) for _, rx, t, weak in rows]


def region_code(title: str) -> int | None:
    if title == "Вся Россия":
        return 0
    return dict(dr.REGIONS).get(title, dr.MORE_REGIONS.get(title))


def make(title: str, start: int = 0, end: int = 0) -> City:
    slug = av.ALL_RUSSIA if title == "Вся Россия" else av.city_slug(title)
    return City(title, slug, region_code(title), start, end)


def find_city(text: str) -> City | None:
    """Первый город в тексте; start/end — где он написан (вместе с предлогом)."""
    low = text.lower().replace("ё", "е")
    for rx, title, weak in _table():
        for m in rx.finditer(low):
            whole = m.group("city").strip() == low.strip()
            if weak and not whole and not m.group("pre"):
                continue
            if _BRAND.get(title, "\0") in low and not m.group("pre"):
                continue
            if m.group("city") in {"нижний", "нижнем"} and not whole and m.group("pre") not in {"в", "из"}:
                continue
            return make(title, m.start(), m.end())
    return None


def from_region(code: int | None) -> City | None:
    """Дром → Авито: город по коду региона."""
    if not code:
        return make("Вся Россия")
    title = dr.REGION_BY_CODE.get(code)
    return make(title) if title else None


def from_slug(slug: str | None) -> City | None:
    """Авито → Дром: город по части адреса."""
    if not slug or slug == av.ALL_RUSSIA:
        return make("Вся Россия")
    return make(av.city_title(slug))
