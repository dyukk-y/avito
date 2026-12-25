"""Деньги словами: «до 50 тысяч», «40–50к», «от 1,2 до 1.5 млн», «5000 р». Одни правила для фразы и для поля «Цена»."""
from __future__ import annotations

import re

NUM = r"(\d{1,3}(?:[ .,]\d{3})+(?!\d)|\d+(?:[.,]\d+)?)"
UNIT = r"\s*(млн\.?|миллион\w*|лям\w*|м(?![\w²])|ты[сщ]\.?\w*|т\.?\s?р\.?(?!\w)|к(?!\w)|k(?!\w))?"
RUB = r"руб(?:л\w+)?(?!\w)\.?"          # не «рубашка» и не «рубанок»
CUR = rf"(\s*(?:{RUB}|р\.?(?!\w)|₽))?"
MONEY = NUM + UNIT + CUR                                     # три группы: число, единица, валюта
_LEAD = r"(?<!\w)(?:(?:цена|бюджет)\w*\s*)?"

# «от 20 до 40к» или «20-40к»; просто «13 pro 256 до 60000» — это не диапазон
RANGE = re.compile(_LEAD + r"(?:от\s*" + MONEY + r"\s*(?:-|–|—|до|по)\s*" + MONEY + r"|" + MONEY + r"\s*(?:-|–|—)\s*" + MONEY
                   + r")(?!\w)")
# «макс» — это ещё и «айфон 13 про макс 256»: ценой считаем, только если рядом единица, рубли или большое число
# «от 16 гб», «до 27 дюймов» — это не деньги
_SIZES = (r"(?:гб|gb|тб|tb|мм|см|метр\w*|м²|м2|кг|л\.?\s?с|литр\w*|дюйм\w*|лет|мес\w*|размер\w*|к?вт|гц|hz|мач|mah|соток|эт\.?|этаж\w*)"
          r"(?!\w)")
SIZE_NEXT = re.compile(r"\s*" + _SIZES)
_SIZE = r"(?!\w)(?!\s*" + _SIZES + ")"
MAX = re.compile(_LEAD + r"(?:до|дешевле|(?<!не\s)(?:меньше|менее|ниже)|не\s+(?:дороже|более|больше|выше)|в\s+пределах|<|"
                 r"((?<!про\s)(?<!pro\s)(?:максимум|макс\.?|max)))\s*" + MONEY + _SIZE)
MIN = re.compile(_LEAD + r"(?:от|дороже|минимум|не\s+(?:дешевле|меньше|менее|ниже)|>)\s*" + MONEY + _SIZE)

_WORDS = {word: n for n, words in {
    1.5: "полтора полутора полторы", 2: "два две двух", 3: "три трех", 4: "четыре четырех", 5: "пять пяти", 6: "шесть шести",
    7: "семь семи", 8: "восемь восьми", 9: "девять девяти", 10: "десять десяти", 15: "пятнадцать пятнадцати", 20: "двадцать двадцати",
    30: "тридцать тридцати", 40: "сорок сорока", 50: "пятьдесят пятидесяти", 60: "шестьдесят шестидесяти", 70: "семьдесят семидесяти",
    80: "восемьдесят восьмидесяти", 90: "девяносто девяноста", 100: "сто ста", 200: "двести двухсот", 300: "триста трехсот",
    400: "четыреста четырехсот", 500: "пятьсот пятисот"}.items() for word in words.split()}
_WORD = re.compile(r"(?<!\w)(" + "|".join(sorted(_WORDS, key=len, reverse=True)) + r")\s+(?=ты[сщ]|млн|миллион|лям)")
_BARE = re.compile(r"(?<![\d.,]\s)(?<![\d.,])(?<!\w)(миллион\w*|лям\w*|млн)\b")
_SUM = re.compile(r"(?<![\d.,])(\d{1,3})\s*(?:млн\.?|миллион\w*|лям\w*)\s+(?:и\s+)?(\d{2,3})"
                  r"(?:\s*(?:ты[сщ]\w*\.?|к|k|т\.?\s?р\.?)(?!\w)|(?=\s*(?:$|руб|₽)))")


def spell(text: str) -> str:
    """Суммы словами → цифрами: «до десяти тысяч», «полмиллиона», «до миллиона», «1 млн 300 тыс»."""
    t = _WORD.sub(lambda m: f"{_WORDS[m[1]]} ", text)
    t = re.sub(r"(?<!\w)(?:пол|полу)\s?(?:миллиона|ляма)(?!\w)", "500 тыс", t)
    t = _BARE.sub(r"1 \1", t)
    return _SUM.sub(lambda m: f"{int(m[1]) * 1000 + int(m[2])} тыс", t)


def value(num: str, unit: str | None = None) -> int:
    n = num.replace(" ", "")
    # «5.000» — пять тысяч, а «1.250 млн» — миллион с четвертью
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", n) and (not unit or len(re.findall(r"[.,]", n)) > 1):
        n = re.sub(r"[.,]", "", n)
    v = float(n.replace(",", "."))
    u = (unit or "").strip().lower()
    if u.startswith(("млн", "миллион", "лям", "м")):
        v *= 1_000_000
    elif u:
        v *= 1000
    return round(v)


def car_unit(num: str, unit: str | None, cur: str | None = None) -> str | None:
    """Про машину говорят «до 900» и «до 2.5»: это тысячи и миллионы, а не рубли."""
    if unit or cur or value(num) >= 10_000:
        return unit
    return "млн" if float(num.replace(" ", "").replace(",", ".")) < 30 else "к"


def short_money(v: int) -> str:
    """«900 тыс», «1.25 млн», «1.5 тыс» — без округления, меняющего смысл."""
    for size, unit in ((1_000_000, "млн"), (1000, "тыс")):
        if v >= size:
            return f"{v / size:.2f}".rstrip("0").rstrip(".") + f" {unit}" if v < 100 * size else f"{v // size} {unit}"
    return str(v)


def pair(a: str, ua: str | None, b: str, ub: str | None) -> tuple[int, int]:
    """Границы диапазона по порядку. «20-50к» — обе цены в тысячах."""
    lo, hi = value(a, ua or (ub if value(a) < 1000 else None)), value(b, ub)
    return min(lo, hi), max(lo, hi)


def find_max(text: str) -> re.Match | None:
    """«до 60к», «не дороже 5000»; «макс» — только рядом с настоящей ценой. Группы: 2 — число, 3 — единица."""
    for m in MAX.finditer(text):
        if not m.group(1) or m.group(3) or m.group(4) or value(m.group(2)) >= 3000:
            return m
    return None


_WHOLE = r"\s*(?:примерно|где-то|около|цена|бюджет)?\s*[:—-]?\s*"
_ONE = re.compile(MONEY)
_RESET = {"-", "—", "–", "0", "нет", "сброс", "сбросить", "любая", "любой", "не важно", "неважно"}


def parse_range(raw: str, car: bool = False) -> tuple[int | None, int | None]:
    """Поле «Цена»: «5000-20000», «от 5 тысяч», «до 20 000 ₽», «40-50к», «-» (сброс). Непонятное — ValueError.

    car — речь о машине: «до 900» — это тысячи, «до 2.5» — миллионы."""
    def unit(num: str, u: str | None, cur: str | None) -> str | None:
        return car_unit(num, u, cur) if car else u

    t = " ".join(raw.lower().replace("ё", "е").split()).strip(" .!")
    t = re.sub(r"(?<=\d)\s*т\.?(?=\s|$|[-–—])(?!\s?р)", "к", t)                     # «до 900т»
    t = spell(t)
    if t in _RESET:
        return None, None
    t = re.sub(r"^" + _WHOLE, "", t)
    lo = hi = None
    if m := RANGE.fullmatch(t):
        g = m.groups()[:6] if m.group(1) else m.groups()[6:]
        lo, hi = pair(g[0], g[1] or (None if g[4] else unit(g[0], None, g[2])), g[3], unit(g[3], g[4], g[5]))
    elif m := _ONE.fullmatch(t):
        hi = value(m.group(1), unit(*m.groups()))
    else:
        rest = t
        if m := find_max(rest):
            hi = value(m.group(2), unit(*m.groups()[1:]))
            rest = (rest[:m.start()] + " " + rest[m.end():]).strip()
        if m := MIN.search(rest):
            lo = value(m.group(1), unit(*m.groups()))
            rest = (rest[:m.start()] + " " + rest[m.end():]).strip()
        if rest.strip(" ,.;и") or (lo is None and hi is None):
            raise ValueError(raw)
        if lo and hi and lo > hi:
            lo, hi = hi, lo
    if max(lo or 0, hi or 0) > 10**11:
        raise ValueError(raw)
    return lo or None, hi or None
