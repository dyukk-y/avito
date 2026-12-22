"""Понимание русского текста объявлений: отрицания, контекст, написания, опечатки.

Зачем: «в залоге» и «не в залоге», «автосалон» и «автосалонам не беспокоить», «кредит от 4%» и «брал в кредит» —
это противоположные вещи, хотя слова одни и те же. Все фильтры ищут слова только через affirmed().
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from difflib import SequenceMatcher
from functools import lru_cache


def rx(*patterns: str) -> re.Pattern:
    return re.compile("|".join(patterns), re.I)


def norm(text: str | None) -> str:
    """Нижний регистр, ё→е, «ps5» → «ps 5», «iphone13» → «iphone 13»."""
    text = (text or "").lower().replace("ё", "е")
    return re.sub(r"(?<=[a-zа-я])(?=\d)|(?<=\d)(?=[a-zа-я])", " ", text)


WORD_RE = re.compile(r"[a-zа-я]+|\d+|\+")


def words(text: str) -> list[str]:
    return WORD_RE.findall(norm(text))


# --------------------------------------------------------------- отрицания и контекст

_SENTENCE_END = re.compile(r"[.!?;\n]")
# Слова, после которых «без …» уже не относится к найденному («без торга, возможен кредит»)
_BREAK = r"(?:возможн\w*|есть|имеется|продаж\w*|оформ\w*|только|но|зато|однако|цена|нужн\w*|требует\w*|находится|можно|будет)"
_NEG_LIST = re.compile(rf"\b(?:без|нет|никаких|ни|отсутству\w+)\b(?:(?!\b{_BREAK}\b)[^:]){{0,60}}$", re.I)
_NEG_NEAR = re.compile(r"\b(?:не|никогда не|ни разу не)\s+(?:[\w-]+\s+){0,2}$", re.I)
_NEG_AFTER = re.compile(
    r"^[\w-]*(?:[\s,/]+(?:[\w-]+)){0,5}?[\s,—-]+(?:"
    r"не\s+(?:интерес|предлаг|беспоко|звон|рассматр|нужн|нужен|надо|треб|наход|состо|был|имеет|числ|беру|прош|обща|пиш|"
    r"использ|разбира|замеч|обнаруж|выявл|тревож|пишу|отвеча)\w*|отсутству\w*|мимо\b|(?:не\s+)?рассматриваю\s+не|просьба\s+не)", re.I)
_NO_AFTER = re.compile(r"^[\w-]*(?:\s+[\w-]+){0,4}\s*[—:-]?\s*\bнет\w{0,1}\b", re.I)
# «арестов, штрафов, залогов нет» — перечисление в родительном падеже (а «в залоге, торга нет» — не отрицание)
_LIST_NO_AFTER = re.compile(r"^(?:\w*(?:ов|ев|ей|ий))(?:(?:,\s*|\s+и\s+)[\w-]+(?:\s+на\s+[\w-]+)?){1,4}\s*[—:-]?\s*\bнет\b", re.I)
_SELF_NEG = re.compile(r"^\W*(?:без|не|нет)\b", re.I)
# Состояние самой вещи («не включается», «экран разбит», «в залоге»). Соседняя часть фразы его не отменяет:
# «без коробки, экран разбит», «на запчасти, звонить не надо» — это всё равно разбит и на запчасти
_STATE = re.compile(r"^\W*(?:не|в|во|на|под|по|после|был\w*)\s|(?:[бл]ит|топлен|топлен+ик|сгорел|умер|залочен|блокирован|исправ[еа]?н|"
                    r"ломан|мертв|крашен|стучит|клинил\w*|тотал)(?:[аоыи]|ый|ая|ое|ые|ой|ую|ого)?$", re.I)
_NEG_LIST_NEAR = re.compile(rf"\b(?:без|нет|никаких|ни|отсутству\w+)\b(?:(?!\b{_BREAK}\b)[^:,]){{0,60}}$", re.I)
_NOT_SOLD = re.compile(r"^[\w-]*\s+не\s+прода(?:ю|м|ем|ет|ж)\w*", re.I)                          # «на запчасти не продаю»
_STATE_AFTER = re.compile(r"^[\w-]*(?:[\s,/]+(?:[\w-]+)){0,5}?[\s,—-]+не\s+(?:наход|состо|числ|был|имеет|замеч|обнаруж|выявл)\w*", re.I)
_CLOSED_AFTER = re.compile(r"^[\w-]*(?:[\s,]+[\w-]+){0,3}\s+(?:погаш|закрыт|снят|выплач|исключ)\w*", re.I)
# Личный опыт продавца, а не предложение: «брал в кредит», «покупалась в автосалоне», «привезена с аукциона»
_PAST = re.compile(r"\b(?:брал\w*|взял\w*|взят\w*|купил\w*|куплен\w*|покупал\w*|приобрет\w*|приобрел\w*|обслужив\w*|привез\w+|"
                   r"пригнан\w*|заказывал\w*|менял\w*|ремонтировал\w*|проверял\w*|проходил\w*|был\w*\s+куплен\w*)\b"
                   r"(?:[\s,]+[\w«».-]+){0,5}[\s,]*$", re.I)


def is_negated(text: str, start: int, end: int, past: bool = False) -> bool:
    """Отрицается ли найденный фрагмент text[start:end] в своём предложении."""
    left_cut = max((m.end() for m in _SENTENCE_END.finditer(text, 0, start)), default=0)
    m = _SENTENCE_END.search(text, end)
    right_cut = m.start() if m else len(text)
    before, after = text[max(left_cut, start - 90):start], text[end:min(right_cut, end + 70)]
    word_end = re.match(r"\w*", after).group()                                # type: ignore[union-attr]
    state = bool(_STATE.search(text[start:end] + word_end))
    if _NEG_NEAR.search(before) or (_NEG_LIST_NEAR if state else _NEG_LIST).search(before):
        return True
    near = after[len(word_end):].split(",", 1)[0] if state else after           # дальше запятой — уже о другом
    if _NEG_AFTER.search(near) or (state and (_STATE_AFTER.search(after) or _NOT_SOLD.search(after))) or _CLOSED_AFTER.search(after):
        return True
    if not _SELF_NEG.search(text[start:end]):          # «без документов, торга нет» — это всё ещё «без документов»
        tail = re.search(r"[\w-]*$", text[:end]).group()    # type: ignore[union-attr]
        if _NO_AFTER.search(after) or _LIST_NO_AFTER.search(tail + after):
            return True
    return bool(past and _PAST.search(before))


def affirmed(pattern: re.Pattern, text: str | None, past: bool = False) -> re.Match | None:
    """Первое совпадение, которое в тексте именно утверждается, а не отрицается («не битый», «залогов нет»).

    past=True — личный опыт продавца («брал в кредит») тоже не считается.
    """
    if not text:
        return None
    text = text.replace("ё", "е").replace("Ё", "Е")
    for m in pattern.finditer(text):
        if not is_negated(text, m.start(), m.end(), past):
            return m
    return None


def count_affirmed(patterns: Iterable[re.Pattern], text: str, past: bool = False) -> int:
    """Сколько РАЗНЫХ признаков встретилось."""
    return sum(1 for p in patterns if affirmed(p, text, past))


# --------------------------------------------------------------- слова запроса ↔ слова названия

# Единицы и служебные слова — их наличие в названии не проверяем
STOP_TOKENS = {
    "для", "и", "или", "в", "на", "с", "со", "по", "от", "до", "бу", "б", "у", "новый", "новая", "новое", "новые",
    "купить", "продам", "продаю", "цена", "дешево", "недорого", "срочно", "the", "a", "of", "хороший", "хорошее",
    "gb", "гб", "tb", "тб", "мм", "см", "кг", "gen", "дюймов", "штук", "шт", "оригинал",
}

_ALIAS_GROUPS: list[tuple[str, ...]] = [
    ("iphone", "айфон", "ифон"), ("ipad", "айпад"), ("macbook", "макбук"), ("airpods", "аирподс", "эйрподс", "айрподс"),
    ("imac", "аймак"), ("samsung", "самсунг"), ("xiaomi", "сяоми", "ксиоми", "mi"), ("redmi", "редми"), ("poco", "поко"),
    ("galaxy", "галакси", "гелекси"), ("honor", "хонор"), ("huawei", "хуавей", "хуавэй"), ("realme", "реалми"),
    ("pro", "про"), ("max", "макс"), ("plus", "плюс", "+"), ("mini", "мини"), ("ultra", "ультра"), ("lite", "лайт"),
    ("air", "аир", "эйр"), ("slim", "слим"), ("super", "супер"),
    ("playstation", "ps", "плейстейшен", "плейстейшн", "пс", "сонька"), ("xbox", "иксбокс", "хбокс"),
    ("nintendo", "нинтендо"), ("switch", "свитч"), ("dyson", "дайсон"), ("apple", "эпл", "эппл"), ("sony", "сони"),
    ("watch", "вотч", "часы"), ("ноутбук", "laptop", "notebook", "нетбук"), ("телефон", "смартфон", "phone"),
    ("велосипед", "велик", "bike"), ("диван", "софа"), ("lego", "лего"), ("nike", "найк"), ("adidas", "адидас"),
    ("reebok", "рибок"), ("force", "форс"), ("jordan", "джордан"), ("canon", "кэнон", "канон"), ("nikon", "никон"),
    ("bosch", "бош"), ("lg", "элджи"), ("philips", "филипс"), ("karcher", "керхер"), ("dewalt", "девольт"),
    ("yamaha", "ямаха"), ("ikea", "икеа"), ("gopro", "гопро"), ("dji", "диджиай"), ("jbl", "джибиэль"),
    ("телевизор", "tv", "тв"), ("видеокарта", "gpu"), ("процессор", "cpu"), ("thinkpad", "синкпад"),
    ("toyota", "тойота"), ("honda", "хонда"), ("nissan", "ниссан"), ("bmw", "бмв"), ("mercedes", "мерседес"),
    ("audi", "ауди"), ("kia", "киа", "кия"), ("hyundai", "хендай", "хундай"), ("volkswagen", "фольксваген"),
    ("lada", "лада", "ваз"), ("ford", "форд"), ("mazda", "мазда"), ("lexus", "лексус"), ("camry", "камри"),
]
ALIASES: dict[str, set[str]] = {}
for _g in _ALIAS_GROUPS:
    for _w in _g:
        ALIASES.setdefault(_w, set()).update(set(_g) - {_w})

# Версии модели: «13» и «13 Pro» — разные вещи
VARIANTS = {"pro": "pro", "про": "pro", "max": "max", "макс": "max", "mini": "mini", "мини": "mini", "plus": "plus",
            "плюс": "plus", "+": "plus", "ultra": "ultra", "ультра": "ultra", "se": "se", "lite": "lite", "лайт": "lite",
            "fe": "fe", "ti": "ti", "super": "super", "супер": "super", "air": "air", "аир": "air", "эйр": "air"}

_ENDINGS = {"а", "я", "ы", "и", "у", "ю", "е", "о", "ом", "ем", "ой", "ей", "ов", "ев", "ам", "ям", "ах", "ях", "ик", "ики",
            "ика", "ка", "ки", "ок", "ые", "ый", "ая", "ое"}


def _is_cyr(w: str) -> bool:
    return "а" <= w[:1] <= "я"


_CYR = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюя",
                ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f",
                 "h", "ts", "ch", "sh", "sh", "", "i", "", "e", "u", "a"], strict=True))


@lru_cache(maxsize=8192)
def phonetic(word: str) -> str:
    """Как слово звучит — одинаково для «Bosch»/«бош», «Makita»/«макита», «Philips»/«филипс»."""
    if _is_cyr(word):
        out = "".join(_CYR.get(ch, ch) for ch in word)
    else:
        out = word
        for a, b in (("sch", "sh"), ("ck", "k"), ("ph", "f"), ("th", "t"), ("qu", "kv"), ("ie", "i"), ("ee", "i"), ("oo", "u"),
                     ("ce", "se"), ("ci", "si"), ("cy", "si"), ("ch", "\0"), ("c", "k"), ("\0", "ch"), ("q", "k"),
                     ("x", "ks"), ("w", "v"), ("y", "i"), ("j", "dzh")):
            out = out.replace(a, b)
        if len(out) > 4 and out.endswith("e"):
            out = out[:-1]
    return re.sub(r"(.)\1+", r"\1", out)


@lru_cache(maxsize=65536)
def word_match(token: str, word: str) -> bool:
    """Подходит ли слово из названия под слово запроса (формы, синонимы, транслит, опечатки)."""
    if token == word:
        return True
    if token.isdigit() or word.isdigit():
        return False
    if word in ALIASES.get(token, ()):
        return True
    if min(len(token), len(word)) < 3:
        return False
    if _is_cyr(token) and _is_cyr(word):
        if len(token) <= 3:
            return False
        if len(token) == 4:
            return word.startswith(token) and word[4:] in _ENDINGS
        stem = token[:-1] if len(token) <= 6 else token[:-2]
        if word.startswith(stem) or (len(stem) >= 6 and stem in word):
            return True
    elif not _is_cyr(token) and not _is_cyr(word):
        if len(token) >= 5 and word.startswith(token):
            return True
    else:                                                    # «бош» ↔ «Bosch»
        a, b = phonetic(token), phonetic(word)
        if min(len(a), len(b)) >= 3 and a == b:
            return True
        return min(len(a), len(b)) >= 5 and SequenceMatcher(None, a, b).ratio() >= 0.85
    # опечатка: «кросовки» ≈ «кроссовки»
    return (len(token) >= 5 and abs(len(token) - len(word)) <= 2
            and SequenceMatcher(None, token, word).ratio() >= 0.82)


def query_tokens(query: str) -> list[str]:
    out = []
    for w in words(query):
        if w not in STOP_TOKENS and (len(w) >= 2 or w.isdigit()) and w not in out:
            out.append(w)
    return out


def _with_pairs(ws: list[str]) -> list[str]:
    """Слова и склейки соседних: «Mac Book» → «macbook», «Play Station» → «playstation»."""
    pairs = [a + b for a, b in zip(ws, ws[1:], strict=False) if a.isalpha() and b.isalpha() and _is_cyr(a) == _is_cyr(b)]
    return ws + pairs


def missing_tokens(title: str, tokens: list[str]) -> list[str]:
    """Каких слов запроса нет в названии."""
    ws = _with_pairs(words(title))
    return [t for t in tokens if not any(word_match(t, w) for w in ws)]


def first_hit(tokens: list[str], text: str) -> int:
    """Позиция первого слова запроса в уже нормализованном тексте (или −1)."""
    ms = list(WORD_RE.finditer(text))
    for i, m in enumerate(ms):
        if any(word_match(t, m.group()) for t in tokens if not t.isdigit()):
            return m.start()
        if i + 1 < len(ms) and any(word_match(t, m.group() + ms[i + 1].group()) for t in tokens if len(t) > 5):
            return m.start()
    return -1


def variants_in(text: str) -> set[str]:
    return {VARIANTS[w] for w in words(text) if w in VARIANTS}
