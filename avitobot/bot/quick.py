"""⚡ Отслеживание одной фразой: «айфон 13 про до 50к москва», «камри от 2018 до 2 млн новосиб автомат».

Фраза разбирается по частям: пробег → годы → цена → город → параметры машины → что осталось — это запрос.
Без Telegram и без сети, поэтому легко проверяется тестами.
"""
from __future__ import annotations

import re

from .. import geo, money
from ..avito import urls as av
from ..drom import urls as dr
from ..drom.models import bare_model, find_model
from ..money import NUM as _NUM
from ..money import RUB
from ..money import UNIT as _UNIT

_YEAR = r"((?:19[89]|20[0-4])\d)"
_YEAR_WORD = r"(?:\s*(?:года?|годов|гг?\.?)(?!\w))"

_KM = re.compile(r"(?:с\s+)?пробег\w*\s*[:—-]?\s*(?:до|не\s+более|не\s+больше|меньше|менее|<)?\s*" + _NUM + _UNIT
                 + r"\s*(?:км)?(?!\w)|(?:до|не\s+более|меньше|менее)\s*" + _NUM + _UNIT + r"\s*(?:км|километр\w*)(?!\w)")
_YEARS_RANGE = re.compile(r"(?<!\w)(?:(?:с|от)\s*)?" + _YEAR + r"\s*(?:-|–|—|до|по)\s*" + _YEAR + r"(?!\s*(?:к|k|т\.?р|тыс|млн|руб|р|₽))"
                          + _YEAR_WORD + "?(?!\\w)")
_NO_SUM = r"(?!\s*(?:к|k|т\.?р|тыс|млн|руб|р|₽)(?!\w))"
_YEAR_MIN = re.compile(r"(?<!\w)(?<!не\s)(?:от|с|после|новее|моложе|младше|выше|свежее|не\s+старше|не\s+ниже|старше\s+не)\s+" + _YEAR
                       + _NO_SUM + _YEAR_WORD + r"?(?![\w])|(?<!\w)" + _YEAR + r"\s*(?:\+|и\s+(?:новее|моложе|выше))")
# «до 2015» бывает и ценой, поэтому тут нужно слово «год», а «старше 2015» — уже точно год
_YEAR_MAX = re.compile(r"(?<!\w)(?:до\s+" + _YEAR + _NO_SUM + _YEAR_WORD + r"|(?:не\s+(?:новее|моложе|младше|выше)|старше|ниже)\s+" + _YEAR
                       + _NO_SUM + _YEAR_WORD + r"?)(?!\w)")
_YEAR_TILL = re.compile(r"(?<!\w)до\s+" + _YEAR + _NO_SUM + r"(?!\w)")
_YEAR_ONE = re.compile(r"(?<!\d)" + _YEAR + r"(?!\s*(?:к|k|т\.?р|тыс|млн|руб|р|₽)(?!\w))" + _YEAR_WORD + r"?(?![\w])")

# Цена без слова «до»: «за 50к», «цена 5000», «900 тыс», «5000 руб»
_FLAT = re.compile(r"(?<!\w)(?:(?:за|цен[аыуе]|бюджет\w*)\s*)" + _NUM + _UNIT + r"(?:\s*(?:" + RUB + r"|р\.?(?!\w)|₽))?(?!\w)|"
                   r"(?<!\w)" + _NUM + r"\s*(млн\.?|тыс\.?|к(?!\w)|k(?!\w)|т\.?р\.?)?\s*(?:" + RUB + r"|₽)(?!\w)|"
                   r"(?<!\w)" + _NUM + r"\s*(млн\.?|миллион\w*|тыс\.?|к(?!\w)|k(?!\w))(?!\w)")

_CAR_WORDS: list[tuple[str, str, str]] = [
    ("gearbox", "manual", r"механик\w*|мкпп|на\s+ручке|мт(?!\w)"),
    ("gearbox", "auto", r"автомат\w*|акпп|ат(?!\w)"),
    ("gearbox", "cvt", r"вариатор\w*"), ("gearbox", "robot", r"робот\w*"),
    ("fuel", "diesel", r"дизел\w*"), ("fuel", "petrol", r"бензин\w*"), ("fuel", "hybrid", r"гибрид\w*"),
    ("fuel", "electro", r"электромобил\w*|электрокар\w*"),
    ("drive", "4wd", r"полн\w+\s+привод\w*|4\s?wd|awd|4\s?[xх]\s?4"), ("drive", "front", r"передн\w+\s+привод\w*"),
    ("drive", "rear", r"задн\w+\s+привод\w*"),
]
_FILLERS = re.compile(r"\b(?:куплю|ищу|найди|найти|хочу|купить|нужен|нужна|нужно|нужны|"
                      r"отслеживай|отслеживать|следи(?:\s+за)?|мне|пожалуйста|"
                      r"плиз|недорого|дешево|объявлени\w*|цен[аыуе]|бюджет|(?<!\d\s)руб(?:л\w+)?|"
                      r"в\s+городе|по\s+цене)\b")
_CAR_NOUN = re.compile(r"(?<!\w)(?:авто(?:мобил\w*)?|машин[ауы]|тачк\w)(?!\w)")
_BODY = re.compile(r"(?<!\w)(?:(?:джип|кроссовер|внедорожник|паркетник|седан|х[еэ]тчб[еэ]к|минив[еэ]н|лифтб[еэ]к)(?:а|у|ы|и|ов)?|"
                   r"универсал|(купе))(?!\w)")
_EDGE = re.compile(r"^(?:(?:в|на|с|и|от|до|за|по|а|-|,|\.)\s+)+|(?:\s+(?:в|на|с|и|от|до|за|по|а|-|,|\.))+$|^(?:в|на|с|и|от|до|за|по)$")
_CATS: list[tuple[str, str]] = [          # сначала предмет, потом бренд: «робот-пылесос Xiaomi» — не телефон
    (r"ipad|айпад|планшет", "planshety_i_elektronnye_knigi"),
    (r"macbook|макбук|ноутбук|thinkpad|нетбук", "noutbuki"),
    (r"видеокарт|\brtx|\bgtx|процессор|материнск|ryzen|оперативн\w+\s+памят|\bssd\b", "tovary_dlya_kompyutera"),
    (r"\bps\s?[345]\b|\bпс\s?[45]\b|playstation|плейстейшн|xbox|nintendo|steam\s?deck", "igry_pristavki_i_programmy"),
    (r"airpods|аирподс|наушник|колонк|телевизор|саундбар", "audio_i_video"),
    (r"фотоаппарат|объектив|canon|nikon|gopro", "fototehnika"),
    (r"коляск|автокресл", "tovary_dlya_detey_i_igrushki"),
    (r"диван|шкаф|кровать|кресл|комод|стул|тумб", "mebel_i_interer"),
    (r"холодильник|стиральн|посудомоечн|микроволнов|пылесос|dyson|дайсон|духов\w+\s+шкаф", "bytovaya_tehnika"),
    (r"велосипед|самокат", "velosipedy"),
    (r"кроссовк|кросовк|куртк|пуховик|пальто|джинс|ботинк|плать", "odezhda_obuv_aksessuary"),
    (r"мотоцикл|скутер|питбайк|квадроцикл", "mototsikly_i_mototehnika"),
    (r"iphone|айфон|galaxy|xiaomi|redmi|poco|pixel|смартфон|телефон|honor|realme|"
     r"(?:самсунг|samsung)\s+(?:galaxy\s+|галакси\s+)?[аasсz]\s?\d", "telefony"),
]


# Дешевле 150 ₽ такого не бывает: «айфон до 20» — это 20 тысяч. Мелочи к ним бывают
_DEAR = {"telefony", "noutbuki", "planshety_i_elektronnye_knigi", "fototehnika", "velosipedy", "mototsikly_i_mototehnika",
         "bytovaya_tehnika", "igry_pristavki_i_programmy"}
_SMALL = re.compile(r"чехл|чехол|стекл|пленк|кабел|провод|шнур|заряд|запчаст|диспле|экран|аккумулятор|акб|ремеш|наклейк|коробк|"
                    r"камер[аы]\s|звонок|фильтр|мешк|щетк|насадк|ручк|крышк|кнопк|педал|сидень|замок|держател|игр|диск|геймпад|джойстик")


def car_params(text: str, sure: bool = True) -> tuple[dict, str]:
    """Параметры машины из фразы и остаток текста: «автомат, полный привод, пробег до 100к».

    sure — речь точно о машине: тогда и короткое «электро» — это топливо."""
    t = _clean(text)
    car: dict = {}
    m = _KM.search(t)
    if m:
        num, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        km = money.value(num, unit)
        car["mileage_max"] = km * 1000 if km < 1000 else km
        t = _cut(t, m)
    for key, val, rx in _CAR_WORDS:
        m = re.search(r"(?<!\w)(?:на\s+)?(?:" + rx + r")(?!\w)", t)
        if m:
            car.setdefault(key, []).append(val)
            t = _cut(t, m)
    m = re.search(r"(?<!\w)электро(?!\w)", t) if sure else None
    if m:
        car.setdefault("fuel", []).append("electro")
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
            car["year_max"] = int(m[m.lastindex])
            t = _cut(t, m)
        return car, t
    m = _YEAR_MAX.search(t)
    if not m and sure and (m := _YEAR_TILL.search(t)) and int(m.group(1)) % 100 == 0:
        m = None                                           # «камри до 2000» — скорее 2 миллиона, а «до 2015» — год
    if m:
        return {"year_max": int(m[m.lastindex])}, _cut(t, m)
    m = _YEAR_ONE.search(t)
    if m and sure and not re.search(r"(?:до|от|за)\s*$", t[:m.start()]):
        y = int(m.group(1))
        return {"year_min": y, "year_max": y}, _cut(t, m)
    return {}, t


_CASH = re.compile(r"монет|купюр|банкнот|юбилейн")
_SCREEN = re.compile(r"монитор|телевизор|\bтв\b|\btv\b|матриц|экран|проектор|камер|видеокарт|регистратор|приставк|oled|qled|ips")


def _dear(t: str) -> bool:
    return any(re.search(rx, t) for rx, slug in _CATS if slug in _DEAR) and not _SMALL.search(t)


def _not_money(t: str, m: re.Match) -> bool:
    """«Монитор 2к», «4к телевизор» — разрешение экрана, «1 к 1» — отношение, «монета 10 рублей 2012» — сам товар."""
    word = m.group().strip()
    if "руб" in word and (_CASH.search(t) or re.match(r"\s*" + _YEAR + r"(?!\w)", t[m.end():])):
        return True
    if re.fullmatch(r"за\s*\d{1,2}", word) and not _dear(t):                 # «набор за 1 клик»
        return True
    return bool(re.fullmatch(r"[24568]\s?[кk]", word) and _SCREEN.search(t)
                or re.fullmatch(r"\d+\s+к", word) and re.match(r"\s*\d+(?!\s*(?:шт|мес|гб))", t[m.end():]))


def _price(t: str, is_car: bool = False) -> tuple[int | None, int | None, str]:
    def unit(num: str, u: str | None, cur: str | None = None) -> str | None:
        return money.car_unit(num, u, cur) if is_car else u

    m = money.RANGE.search(t)
    if m:
        a, ua, ca, b, ub, cb = m.groups()[:6] if m.group(1) else m.groups()[6:]
        bare = not (ua or ub or ca or cb or m.group(1) or re.match(r"\s*(?:цена|бюджет)", m.group()))
        lo, hi = money.pair(a, ua or (None if ub else unit(a, None, ca)), b, unit(b, ub, cb))
        no_unit = not (ua or ub or ca or cb)
        if money.SIZE_NEXT.match(t, m.end()) or no_unit and hi < 100 and not is_car and not _dear(t):
            lo, hi, rest = _price(t[:m.start()] + " \x01 " + t[m.end():])      # «платье от 42 до 46», «кресло от 9 до 36 кг» — размер
            return lo, hi, " ".join(rest.replace("\x01", m.group()).split())
        if not (bare and hi < 1000):               # «коляска 2-3», «размер 42-44» — не цена
            return lo or None, hi, _cut(t, m)
    lo = hi = None
    m = money.find_max(t)
    if m:
        hi = money.value(m.group(2), unit(*m.groups()[1:]))
        t = _cut(t, m)
    m = money.MIN.search(t)
    if m:
        lo = money.value(m.group(1), unit(*m.groups()))
        t = _cut(t, m)
    if lo is None and hi is None:
        m = next((m for m in _FLAT.finditer(t) if not _not_money(t, m)), None)
        if m:
            g = m.groups()
            num, u = next((g[i], g[i + 1]) for i in (0, 2, 4) if g[i])
            hi = money.value(num, u)
            t = _cut(t, m)
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    return lo, hi, t


# «Машина», «автомат» и «робот» — не только про автомобили
_NOT_CAR = re.compile(r"стиральн|посудомоечн|сушильн|швейн|вязальн|кофе|пылесос|генератор|мотоблок|культиватор|триммер|косилк|газонокос|"
                      r"снегоубор|бензопил|\bпил[аы]\b|насос|компрессор|пушк|обогревател|котел|плит[аы]|горелк|сварочн|машинк|конструктор|"
                      r"игров\w+|игруш|модель|квадрокоптер|дрон|лодочн|на\s+пульте|радиоуправл|коллекци|кукол|кукл|часы|пистолет|страйкбол|"
                      r"выключател|мойк|мойщик|окон|прицеп|магнитол|кресл|детск")


_RENT = re.compile(r"(?<!\w)(?:сн(?:ять|иму|имаю)|сда(?:м|ю|ется|ются)|(?:в\s+)?аренд\w*|посуточн\w*|"
                   r"на\s+(?:длительн\w+(?:\s+срок)?|сутки))(?!\w)")
_FLAT_WORD = re.compile(r"(?<!\w)(?:кв\.(?!\s*м)|квартир(?!н)\w*)(?!\w)")
_HOMES = [(re.compile(rf"(?<!\w)(?:{rx})(?!\w)"), name, cat) for rx, name, cat in (
    (r"дом(?:а|у|ов)?", "дом", "doma_dachi_kottedzhi"), (r"дач[аиуе]", "дача", "doma_dachi_kottedzhi"),
    (r"коттедж\w*", "коттедж", "doma_dachi_kottedzhi"), (r"таунхаус\w*", "таунхаус", "doma_dachi_kottedzhi"),
    (r"комнат[аыу]", "комната", ""), (r"гараж[аи]?", "гараж", ""), (r"офис[аы]?", "офис", ""))]
_ROOMS = [(re.compile(rf"(?<!\w)(?:{word}натн\w*|{n}\s?-?\s?(?:х\s?-?\s?)?комн\w*\.?|{n}\s?-?\s?к\.?(?=\s*кв))(?!\w)"), f"{n}-к. квартира")
          for n, word in ((1, r"однушк\w*|одноком"), (2, r"двушк\w*|двухком"), (3, r"трешк\w*|трехком"), (4, r"четырехком"))]
_STUDIO = re.compile(r"(?<!\w)студи[яюи](?!\w)")


def _home(t: str) -> tuple[str, str, str, bool] | None:
    """Жильё: (как его называет Авито, раздел, остаток фразы, снять ли). «Сниму однушку» по этим словам на сайте не найти."""
    rent, word = _RENT.search(t), _FLAT_WORD.search(t)
    kind = next(((m, name) for rx, name in _ROOMS if (m := rx.search(t))), None)
    if kind is None and (rent or word) and (m := _STUDIO.search(t)):
        kind = (m, "квартира-студия")
    if kind is None and not word:
        house = next(((m, name, cat) for rx, name, cat in _HOMES if (m := rx.search(t))), None)
        if not house or "колес" in t or not (rent or house[2] and (_price(t)[1] or 0) >= 500_000):
            return None                                    # «кукольный дом до 5к», «дом на колёсах»
        return house[1], house[2], _RENT.sub(" ", _cut(t, house[0])), bool(rent)
    rest = _cut(t, kind[0]) if kind else t
    rest = " ".join(_RENT.sub(" ", re.sub(r"(?<!\w)кв\.?(?!\w)", " ", _FLAT_WORD.sub(" ", rest))).split())
    if not rent and not word and kind and "ушк" not in kind[0].group() and "ешк" not in kind[0].group():
        _, hi, other = _price(_FILLERS.sub(" ", rest))
        if other.strip(" ,.-") and (hi or 0) < 500_000:
            return None                                    # «палатка трёхкомнатная до 10к»
    return kind[1] if kind else "", "kvartiry", rest, bool(rent)


def _cut(t: str, m: re.Match) -> str:
    return " ".join((t[:m.start()] + " " + t[m.end():]).split())


def _clean(text: str) -> str:
    return " ".join(re.sub(r"[«»\"!?;]", " ", text.lower().replace("ё", "е")).split())


def _stem(word: str) -> str:
    return re.sub(r"(?:ами|ями|ов|ев|ей|ой|ых|их|ы|и|а|я|у|ю)$", "", word) if len(word) >= 5 else word


def parse(text: str) -> dict | None:
    """Черновик мастера из фразы. d["_signals"] — что удалось распознать кроме самого запроса; None — текст пустой."""
    t = money.spell(_clean(text))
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

    if home := _home(t):
        kind, cat, t, rent = home
        lo, hi, t = _price(t)
        # Аренда и продажа лежат на Авито вместе, названия одинаковые — различаем по цене
        if rent and not hi:
            hi = 300_000
        if not rent and not lo and (hi or 0) >= 500_000:
            lo = hi // 10
        words = _EDGE.sub("", " ".join(re.sub(r"(?<!\d),|,(?!\d)", " ", _FILLERS.sub(" ", t)).split())).strip(" -.,")
        d.update(pmin=lo, pmax=hi, query=f"{kind} {words}".strip(), cat=cat, site="avito")
        if city:
            d["city"] = city.slug
        d["_signals"] = sorted(signals | ({"category"} if cat else set()) | ({"price"} if lo or hi else set()))
        return d

    # машина ли это: марка, однозначная модель, пробег/коробка/привод или слово «авто»
    brand, brand_word = _find_brand(t)
    model = find_model(t, brand) or (None if brand else _lone_model(t))
    car, rest = car_params(t, sure=bool(brand or model))
    parts = re.search(r"\b(?:запчаст|двигател|мотор|бампер|фар[аы]|дверь|шин[аы]|колес|диск|коврик|чехл|чехол|масло|фильтр|модель|игрушк|"
                      r"гитар|мотоцикл|скутер|квадроцикл|велосипед)", t)
    body = _BODY.search(t)
    like_car = bool(car or _CAR_NOUN.search(t) or (body and not body.group(1)))              # «купе» — ещё и шкаф
    other = _NOT_CAR.search(t) or any(re.search(rx, t) for rx, slug in _CATS if slug != "avtomobili")
    is_auto = not parts and bool(brand or model or (like_car and not other))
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
    lo, hi, t = _price(t, is_auto)
    if lo or hi:
        signals.add("price")
        d["pmin"], d["pmax"] = lo, hi

    if is_auto:
        signals.add("auto")
        if model and model[3]:
            t = re.sub(r"(?<!\w)" + re.escape(model[3]).replace(r"\ ", r"[\s-]*") + r"(?!\w)", " ", re.sub(r"[^\w\s.-]", " ", t), count=1)
        if brand_word:
            t = re.sub(r"(?<!\w)" + re.escape(brand_word) + r"(?!\w)", " ", t, count=1)
        t = _CAR_NOUN.sub(" ", t)
        tail = " ".join(_FILLERS.sub(" ", re.sub(r"[^\w\s.-]", " ", t)).split())
        kind = " ".join(m.group() for m in _BODY.finditer(tail))              # тип кузова — не модель: «джип тойота»
        tail = _EDGE.sub("", " ".join(_BODY.sub(" ", tail).split())).strip(" -.")
        d["brand"], d["brand_name"] = brand, dr.BRAND_BY_SLUG.get(brand, "") if brand else ""
        d["model"], d["model_name"] = (model[1], model[2]) if model else ("", "")
        if brand and not model and re.fullmatch(r"[\w-]+(?: [\w-]+)?", tail):       # модель, которой нет в таблице
            d["model"], d["model_name"] = dr.slugify(tail), tail.title()
            tail = ""
        d["_tail"] = f"{tail} {kind}".strip()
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
        if _dear(words) and (hi or 0) <= 150 and (lo or 0) <= 150 and (lo or hi):
            scale = r"(?<!\d)" + str(hi or lo) + r"\s*(?:р|₽)"                   # «айфон до 20» — это тысячи, «до 20 руб» — рубли
            if not re.search(scale, _clean(text)):
                d["pmin"], d["pmax"] = lo and lo * 1000, hi and hi * 1000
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


def _lone_model(t: str) -> tuple[str, str, str, str] | None:
    """«Нива до 500», «веста 2019 автомат»: кроме модели — только годы, цена и параметры машины. «Калина саженцы» — не машина."""
    word, _, rest = " ".join(_FILLERS.sub(" ", t).split()).partition(" ")
    if not (model := bare_model(word)):
        return None
    car, rest = car_params(rest)
    years, rest = _years(rest, True)
    lo, hi, rest = _price(rest, True)
    return model if not rest.strip(" ,.-") and (car or years or (hi or lo or 0) >= 100_000) else None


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
    model = re.sub(r"-Series$", " серия", re.sub(r"-Class$", "-класс", d.get("model_name", "")))        # как в названиях на Авито
    out.update(site="avito", cat="avtomobili", query=" ".join(f"{brand} {model}".split()))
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
