"""⚡ Отслеживание одной фразой: «айфон 13 про до 50к москва», «камри от 2018 до 2 млн новосиб автомат».

Фраза разбирается по частям: пробег → годы → цена → город → параметры машины → что осталось — это запрос.
Без Telegram и без сети, поэтому легко проверяется тестами.
"""
from __future__ import annotations

import re

from .. import geo
from ..avito import urls as av
from ..drom import urls as dr
from ..drom.models import find_model

_NUM = r"(\d{1,3}(?:[ .]\d{3})+(?!\d)|\d+(?:[.,]\d+)?)"
_UNIT = r"\s*(млн\.?|миллион\w*|лям\w*|м(?![\w²])|тыс\.?\w*|т\.?\s?р\.?(?!\w)|к(?!\w)|k(?!\w))?"
_CUR = r"(?:\s*(?:руб\w*\.?|р\.?(?!\w)|₽))?"
_YEAR = r"((?:19[89]|20[0-4])\d)"
_YEAR_WORD = r"(?:\s*(?:года?|годов|гг?\.?)(?!\w))"
_MONEY = _NUM + _UNIT + _CUR

_KM = re.compile(r"(?:с\s+)?пробег\w*\s*[:—-]?\s*(?:до|не\s+более|не\s+больше|меньше|менее|<)?\s*" + _NUM + _UNIT
                 + r"\s*(?:км)?(?!\w)|(?:до|не\s+более|меньше|менее)\s*" + _NUM + _UNIT + r"\s*(?:км|километр\w*)(?!\w)")
_YEARS_RANGE = re.compile(r"(?:с|от)?\s*" + _YEAR + r"\s*(?:-|–|—|до|по)\s*" + _YEAR + r"(?!\s*(?:к|k|т\.?р|тыс|млн|руб|р|₽))"
                          + _YEAR_WORD + "?(?!\\w)")
_YEAR_MIN = re.compile(r"(?:от|с|после|новее|не\s+старше|старше\s+не)\s+" + _YEAR + r"(?!\s*(?:к|k|т\.?р|тыс|млн|руб|р|₽)(?!\w))"
                       + _YEAR_WORD + r"?(?![\w])|" + _YEAR + r"\s*(?:\+|и\s+(?:новее|моложе|выше))")
_YEAR_MAX = re.compile(r"(?:до|не\s+новее|старше)\s+" + _YEAR + r"(?!\s*(?:к|k|т\.?р|тыс|млн|руб|р|₽)(?!\w))" + _YEAR_WORD + r"(?!\w)")
_YEAR_ONE = re.compile(r"(?<!\d)" + _YEAR + r"(?!\s*(?:к|k|т\.?р|тыс|млн|руб|р|₽)(?!\w))" + _YEAR_WORD + r"?(?![\w])")

# «от 20 до 40к» или «20-40к»; просто «13 pro 256 до 60000» — это не диапазон
_RANGE = re.compile(r"(?<!\w)(?:(?:цена|бюджет)\w*\s*)?(?:от\s*" + _MONEY + r"\s*(?:-|–|—|до|по)\s*" + _MONEY + r"|"
                    + _MONEY + r"\s*(?:-|–|—)\s*" + _MONEY + r")(?!\w)")
_MAX = re.compile(r"(?<!\w)(?:(?:цена|бюджет)\w*\s*)?"
                  r"(?:до|дешевле|не\s+дороже|максимум|макс\.?|в\s+пределах|не\s+более|<)\s*" + _MONEY + r"(?!\w)")
_MIN = re.compile(r"(?<!\w)(?:(?:цена|бюджет)\w*\s*)?(?:от|дороже|минимум|не\s+дешевле)\s*" + _MONEY + r"(?!\w)")
_FLAT = re.compile(r"(?<!\w)(?:(?:за|цена|бюджет)\w*\s*)" + _MONEY + r"(?!\w)|"
                   r"(?<!\w)" + _NUM + r"\s*(млн\.?|тыс\.?|к(?!\w)|k(?!\w)|т\.?р\.?)?\s*(?:руб\w*\.?|₽)(?!\w)|"
                   r"(?<!\w)" + _NUM + r"\s*(млн\.?|миллион\w*|тыс\.?|к(?!\w)|k(?!\w))(?!\w)")

_CAR_WORDS: list[tuple[str, str, str]] = [
    ("gearbox", "manual", r"механик\w*|мкпп|на\s+ручке|мт(?!\w)"),
    ("gearbox", "auto", r"автомат\w*|акпп|ат(?!\w)"),
    ("gearbox", "cvt", r"вариатор\w*"), ("gearbox", "robot", r"робот\w*"),
    ("fuel", "diesel", r"дизел\w*"), ("fuel", "petrol", r"бензин\w*"), ("fuel", "hybrid", r"гибрид\w*"),
    ("fuel", "electric", r"электромобил\w*"),
    ("drive", "4wd", r"полн\w+\s+привод\w*|4\s?wd|awd|4\s?[xх]\s?4"), ("drive", "front", r"передн\w+\s+привод\w*"),
    ("drive", "rear", r"задн\w+\s+привод\w*"),
]
_FILLERS = re.compile(r"\b(?:куплю|ищу|найди|найти|хочу|купить|нужен|нужна|нужно|нужны|"
                      r"отслеживай|отслеживать|следи(?:\s+за)?|мне|пожалуйста|"
                      r"плиз|недорого|дешево|объявлени\w*|цен\w*|бюджет|руб\w*|рубл\w*|машин[ауы]|авто(?:мобил\w*)?|тачк\w*|"
                      r"в\s+городе|по\s+цене)\b")
_EDGE = re.compile(r"^(?:(?:в|на|с|и|от|до|за|по|а|-|,|\.)\s+)+|(?:\s+(?:в|на|с|и|от|до|за|по|а|-|,|\.))+$|^(?:в|на|с|и|от|до|за|по)$")
_CATS: list[tuple[str, str]] = [
    (r"ipad|айпад|планшет", "planshety_i_elektronnye_knigi"),
    (r"iphone|айфон|galaxy|xiaomi|redmi|poco|pixel|смартфон|телефон|honor|realme|самсунг\s+[аas]\d", "telefony"),
    (r"macbook|макбук|ноутбук|thinkpad|нетбук", "noutbuki"),
    (r"видеокарт|\brtx|\bgtx|процессор|материнск|ryzen|оперативн\w+\s+памят|\bssd\b", "tovary_dlya_kompyutera"),
    (r"\bps\s?[345]\b|\bпс\s?[45]\b|playstation|плейстейшн|xbox|nintendo|steam\s?deck", "igry_pristavki_i_programmy"),
    (r"airpods|аирподс|наушник|колонк|телевизор|саундбар", "audio_i_video"),
    (r"фотоаппарат|объектив|canon|nikon|gopro", "fototehnika"),
    (r"диван|шкаф|кровать|кресл|комод|стул|тумб", "mebel_i_interer"),
    (r"холодильник|стиральн|посудомоечн|микроволнов|пылесос|dyson|дайсон|духов\w+\s+шкаф", "bytovaya_tehnika"),
    (r"велосипед|самокат", "velosipedy"),
    (r"кроссовк|кросовк|куртк|пуховик|пальто|джинс|ботинк|плать", "odezhda_obuv_aksessuary"),
    (r"коляск|автокресл", "tovary_dlya_detey_i_igrushki"),
    (r"мотоцикл|скутер|питбайк|квадроцикл", "mototsikly_i_mototehnika"),
]


def _value(num: str, unit: str | None) -> int:
    n = num.replace(" ", "")
    n = n.replace(".", "") if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", n) else n.replace(",", ".")
    v = float(n)
    u = (unit or "").strip().lower()
    if u.startswith(("млн", "миллион", "лям", "м")):
        v *= 1_000_000
    elif u:
        v *= 1000
    return int(v)


def _pair(a: str, ua: str | None, b: str, ub: str | None) -> tuple[int, int]:
    lo = _value(a, ua or (ub if _value(a, None) < 1000 else None))      # «20-50к» — обе цены в тысячах
    hi = _value(b, ub)
    return min(lo, hi), max(lo, hi)


def car_params(text: str) -> tuple[dict, str]:
    """Параметры машины из фразы и остаток текста: «автомат, полный привод, пробег до 100к»."""
    t = _clean(text)
    car: dict = {}
    m = _KM.search(t)
    if m:
        num, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        km = _value(num, unit)
        car["mileage_max"] = km * 1000 if km < 1000 else km
        t = _cut(t, m)
    for key, val, rx in _CAR_WORDS:
        m = re.search(r"(?<!\w)(?:на\s+)?(?:" + rx + r")(?!\w)", t)
        if m:
            car.setdefault(key, []).append(val)
            t = _cut(t, m)
    m = re.search(r"(?<!\w)(?:не\s*бит\w+|без\s+дтп|без\s+аварий|целая|не\s*крашен\w+)(?!\w)", t)
    if m:
        car["no_damaged"] = True
        t = _cut(t, m)
    return car, t


def _years(t: str, sure: bool) -> tuple[dict, str]:
    """Годы. sure — это точно машина: тогда «от 2018» без слова «год» тоже год, а не цена."""
    def ok(m: re.Match) -> bool:
        return sure or bool(re.search(_YEAR_WORD + r"\s*$", m.group()))
    m = _YEARS_RANGE.search(t)
    if m and ok(m):
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        return {"year_min": a, "year_max": b}, _cut(t, m)
    m = _YEAR_MIN.search(t)
    if m and (ok(m) or m.group(2)):
        car = {"year_min": int(m.group(1) or m.group(2))}
        t = _cut(t, m)
        m = _YEAR_MAX.search(t)
        if m:
            car["year_max"] = int(m.group(1))
            t = _cut(t, m)
        return car, t
    m = _YEAR_MAX.search(t)
    if m:
        return {"year_max": int(m.group(1))}, _cut(t, m)
    m = _YEAR_ONE.search(t)
    if m and sure and not re.search(r"(?:до|от|за)\s*$", t[:m.start()]):
        y = int(m.group(1))
        return {"year_min": y, "year_max": y}, _cut(t, m)
    return {}, t


def _price(t: str) -> tuple[int | None, int | None, str]:
    m = _RANGE.search(t)
    if m:
        g = m.groups()[:4] if m.group(1) else m.groups()[4:]
        bare = not (g[1] or g[3] or m.group(1) or re.match(r"\s*(?:цена|бюджет)", m.group()))
        lo, hi = _pair(*g)
        if not (bare and hi < 1000):               # «коляска 2-3», «размер 42-44» — не цена
            return lo or None, hi, _cut(t, m)
    lo = hi = None
    m = _MAX.search(t)
    if m:
        hi = _value(m.group(1), m.group(2))
        t = _cut(t, m)
    m = _MIN.search(t)
    if m:
        lo = _value(m.group(1), m.group(2))
        t = _cut(t, m)
    if lo is None and hi is None:
        m = _FLAT.search(t)
        if m:
            g = m.groups()
            num, unit = next((g[i], g[i + 1]) for i in (0, 2, 4) if g[i])
            hi = _value(num, unit)
            t = _cut(t, m)
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    return lo, hi, t


def _cut(t: str, m: re.Match) -> str:
    return " ".join((t[:m.start()] + " " + t[m.end():]).split())


def _clean(text: str) -> str:
    return " ".join(re.sub(r"[«»\"!?;]", " ", text.lower().replace("ё", "е")).split())


def _stem(word: str) -> str:
    return re.sub(r"(?:ами|ями|ов|ев|ей|ой|ых|их|ы|и|а|я|у|ю)$", "", word) if len(word) >= 5 else word


def parse(text: str) -> dict | None:
    """Черновик мастера из фразы. d["_signals"] — что удалось распознать кроме самого запроса; None — текст пустой."""
    t = _clean(text)
    if not t:
        return None
    signals: set[str] = set()
    d: dict = {"stop": [], "car": {}}

    site = ""
    m = re.search(r"(?<!\w)(?:на\s+)?(дром\w?|drom|авито|avito)(?!\w)", t)
    if m:
        site = "drom" if m.group(1).startswith(("дром", "drom")) else "avito"
        t = _cut(t, m)
        signals.add("site")

    # город — до цен: «в омске», а не «в» + «омске»
    city = geo.find_city(t)
    if city:
        t = " ".join((t[:city.start] + " " + t[city.end:]).split())
        signals.add("city")

    stop = []
    for m in list(re.finditer(r"(?<!\w)без\s+(дтп|[а-яa-z]{4,})", t))[::-1]:
        word = m.group(1)
        if word in {"дтп", "аварий"} or word.startswith("пробег"):
            continue
        if word.startswith(("посредник", "перекуп", "магазин", "салон")):
            d["private"] = True
        else:
            stop.append(_stem(word))
        t = _cut(t, m)
    if stop:
        d["own_stop"] = ", ".join(reversed(stop))
    m = re.search(r"(?<!\w)(?:от\s+|только\s+|у\s+)?(?:частник\w*|частных\s+лиц|собственник\w*)(?!\w)", t)
    if m:
        d["private"] = True
        t = _cut(t, m)
    m = re.search(r"(?<!\w)с\s+(?:авито\s+)?доставкой(?!\w)", t)
    if m:
        d["delivery"] = True
        t = _cut(t, m)

    # машина ли это: марка, однозначная модель, пробег/коробка/привод или слово «авто»
    brand, brand_word = _find_brand(t)
    model = find_model(t, brand)
    car, rest = car_params(t)
    parts = re.search(r"\b(?:запчаст|двигател|мотор|бампер|фар[аы]|дверь|шин[аы]|колес|диск|коврик|чехл|чехол|масло|фильтр|модель|игрушк|"
                      r"гитар|мотоцикл|скутер|квадроцикл|велосипед)", t)
    is_auto = not parts and bool(brand or model or car or re.search(r"(?<!\w)(?:авто(?:мобил\w*)?|машин[ауы]|тачк\w)(?!\w)", t))
    if is_auto:
        t = rest
        if car:
            signals.add("car")
        years, t = _years(t, True)
        if not brand and not model:           # «авто до 500к»
            brand_word = ""
        if model:
            brand = model[0]
        car.update(years)
        if years:
            signals.add("year")
        d["car"] = car
    lo, hi, t = _price(t)
    if lo or hi:
        signals.add("price")
        d["pmin"], d["pmax"] = lo, hi

    if is_auto:
        signals.add("auto")
        if model:
            t = re.sub(r"(?<!\w)" + re.escape(model[3]).replace(r"\ ", r"[\s-]*") + r"(?!\w)", " ", re.sub(r"[^\w\s-]", " ", t), count=1)
        if brand_word:
            t = re.sub(r"(?<!\w)" + re.escape(brand_word) + r"(?!\w)", " ", t, count=1)
        tail = " ".join(_FILLERS.sub(" ", re.sub(r"[^\w\s.-]", " ", t)).split())
        tail = _EDGE.sub("", tail).strip(" -.")
        d["brand"], d["brand_name"] = brand, dr.BRAND_BY_SLUG.get(brand, "") if brand else ""
        d["model"], d["model_name"] = (model[1], model[2]) if model else ("", "")
        if brand and not model and re.fullmatch(r"[\w-]+(?: [\w-]+)?", tail):       # модель, которой нет в таблице
            d["model"], d["model_name"] = dr.slugify(tail), tail.title()
            tail = ""
        d["_tail"] = tail
        d["site"] = site or "drom"
        if d["site"] == "avito":
            d = to_avito(d)
    else:
        words = " ".join(re.sub(r"(?<!\d),|,(?!\d)", " ", _FILLERS.sub(" ", t)).split())
        words = _EDGE.sub("", words).strip(" -.,")
        if not words:
            return None
        d["query"] = _original(text, words)
        d["cat"] = next((slug for rx, slug in _CATS if re.search(rx, words)), "")
        if d["cat"]:
            signals.add("category")
        d["site"] = "avito"
    if city:
        d["city"] = city.slug
        if city.region is not None:
            d["region"] = city.region or None
        if d["site"] == "drom":
            d.pop("city")
        else:
            d.pop("region", None)
    d["_signals"] = sorted(signals)
    return d


def _find_brand(t: str) -> tuple[str, str]:
    words = t.replace(",", " ").split()
    known = dr.BRAND_BY_SLUG
    for n in (2, 1):
        for i in range(len(words) - n + 1):
            chunk = " ".join(words[i:i + n])
            slug = dr.find_brand(chunk)
            if slug in known and (chunk in dr.BRAND_ALIASES or slug == dr.slugify(chunk) or chunk == known[slug].lower()):
                return slug, chunk
    return "", ""


def _original(source: str, words: str) -> str:
    """Возвращает запрос так, как его написал человек (регистр, «ё»), — для названия и ссылки."""
    low = source.lower().replace("ё", "е")
    i = low.find(words)
    return (source[i:i + len(words)] if i >= 0 else words)[:100]


# ------------------------------------------------------------------ 🔀 Авито ⇄ Дром

def is_car_draft(d: dict) -> bool:
    if d.get("manual_url"):
        return False
    return d.get("site") == "drom" or d.get("cat") == "avtomobili"


def to_avito(d: dict) -> dict:
    """Черновик Дрома → такой же поиск на Авито (год, коробку и пробег бот проверяет сам)."""
    out = {k: v for k, v in d.items() if k not in {"brand", "brand_name", "model", "model_name", "region", "fallback_model"}}
    brand = {"lada": "lada", "uaz": "уаз", "gaz": "газ"}.get(d.get("brand", ""), d.get("brand_name", ""))
    out.update(site="avito", cat="avtomobili", query=" ".join(f"{brand} {d.get('model_name', '')}".split()))
    if "region" in d:
        city = geo.from_region(d["region"])
        out["city"] = city.slug if city else av.ALL_RUSSIA
    return out


def to_drom(d: dict) -> dict:
    """Поиск машин на Авито → такой же на Дроме."""
    q = _clean(d.get("query", ""))
    brand, _ = _find_brand(q)
    model = find_model(q, brand)
    out = {k: v for k, v in d.items() if k not in {"cat", "query", "city", "private", "delivery", "title_only", "exact"}}
    brand = brand or (model[0] if model else "")
    out.update(site="drom", brand=brand, brand_name=dr.BRAND_BY_SLUG.get(brand, ""), model=model[1] if model else "",
               model_name=model[2] if model else "")
    if "city" in d:
        city = geo.from_slug(d["city"])
        out["region"] = (city.region or None) if city else None
    return out
