"""🛡 Похоже ли сообщение продавца на обман: поддельные ссылки, коды из СМС, предоплата, увод из чата площадки.

Каждый вывод — с причиной. Если ничего не нашлось, это не гарантия честности, и бот так и говорит.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urlparse

from .lang import affirmed, rx

LIMIT = 4096                     # длина сообщения в Telegram; длиннее — только чтобы нас занять
OFFICIAL = {"avito.ru", "drom.ru", "avito.st", "avito.page.link"}
# сюда продавец может звать честно, но это уже не площадка: защиты сделки там нет
MESSENGERS = {"wa.me", "whatsapp.com", "t.me", "telegram.me", "vk.com", "vk.me", "viber.com", "max.ru"}
SHORT = {"clck.ru", "bit.ly", "goo.su", "vk.cc", "tinyurl.com", "is.gd", "t.ly", "cutt.ly", "u.to", "qps.ru", "shorturl.at", "tiny.cc",
         "rb.gy", "clc.li", "goo.gl", "ow.ly", "surl.li"}
# слова, которыми поддельные сайты притворяются доставкой и оплатой
BAIT = re.compile(r"avito|avlto|aviito|av1to|awito|avitto|drom|youla|cdek|sdek|boxberry|pochta|dostav|deliver|oplat|payment|"
                  r"safe-?deal|bezopas|sdelk|order|zakaz|авито|дром|сдэк|доставк|оплат", re.I)
BRAND = re.compile(r"av[il1]i?t{1,2}[o0]|awito|авито|(?<![a-z])drom(?![a-z])|дром", re.I)
REAL_DELIVERY = {"cdek.ru", "pochta.ru", "boxberry.ru", "youla.ru", "pek.ru", "dellin.ru", "yandex.ru", "ozon.ru", "5post.ru"}
_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"'«»]+|(?<![@\w.-])(?:[a-zа-я0-9-]+\.)+(?:ru|com|net|org|su|рф|xyz|site|online|shop|store|top|"
                  r"info|pro|club|link|live|me|cc|io|app|space|website|fun|icu|cfd|click|biz|vip|pw|tk|ml|ga|help|center|ink)"
                  r"(?![\w-])(?:/[^\s<>\"'«»]*)?", re.I)

# просьба к покупателю: «продиктуйте», «назови», «пришлите»
_GIVE = (r"\b(?:назов(?:и|ите)|продиктуй(?:те)?|пришли(?:те)?|скинь(?:те)?|скажи(?:те)?|сообщи(?:те)?|отправь(?:те)?|введи(?:те)?|"
         r"укажи(?:те)?|дай(?:те)?|напиши(?:те)?)\b")
_SEND = r"\b(?:оформ|сдела|созда|пришл|скин|скид|отправ|кин|дам|дад)"
_FEW = r"(?:\w+\s+){0,3}"

DANGER = [
    (rx(r"код\w*\s+(?:из|с|от)\s+(?:смс|sms|сообщени)", r"(?:смс|sms)[\s-]*код", rf"{_GIVE}\s+{_FEW}код",
        rf"\bкод\w*\b[^.!?\n]{{0,40}}{_GIVE}", r"\bcvv?2?\b", r"\bцвв\b", r"три\s+цифры\s+(?:на|с)\s+оборот", r"срок\s+действия\s+карт",
        rf"{_GIVE}\s+{_FEW}(?:цифр|парол)", r"(?:данны|реквизит)\w*\s+(?:вашей\s+|своей\s+)?карт",
        rf"{_GIVE}\s+{_FEW}карт\w*(?!\w*\s+памят)", r"карт\w*\s+с\s+(?:двух|обеих)\s+сторон"),
     "Просит код или данные карты",
     "Они нужны только для списания денег. Чтобы вернуть вам излишек или принять оплату, продавцу хватает номера телефона."),
    (rx(r"any\s?desk", r"rust\s?desk", r"team\s?viewer", r"\.apk\b",
        rf"\b(?:установи|скача|поставь|загрузи)\w*\s+{_FEW}(?:приложени|программ)",
        r"(?:включи|покажи|демонстрац)\w*\s+экран", r"\b(?:открой|скачай)(?:те)?\s+(?:\w+\s+)?(?:вложени|файл|архив)"),
     "Просит установить программу или показать экран", "Так получают доступ к телефону и банку. Для покупки ничего ставить не нужно."),
    (rx(r"безопасн\w+\s+счет", r"служб\w+\s+безопасност", r"подтверд\w+\s+(?:карт|баланс|платеж)", r"(?:баланс|сумм)\w*\s+на\s+карт",
        r"на\s+карте\s+должн"),
     "Говорит про «безопасный счёт», баланс или подтверждение карты", "Так пишут только мошенники. Прекратите переписку."),
]
AHEAD = ("Просит деньги вперёд", "Не переводите ничего до осмотра. Если товар далеко — только Авито Доставка через кнопку в объявлении.")
OWN_LINK = ("Предлагает оформить доставку или оплату по своей ссылке",
            "Доставка на Авито оформляется только кнопкой в объявлении. Ссылку «на оплату» продавец не присылает никогда.")
UNSEEN = ("Не может показать товар сам", "Если увидеть и проверить нельзя, а цена хорошая, чаще всего товара нет.")
AWAY = ("Зовёт из чата площадки", "В чате Авито и Дрома поддельные ссылки блокируются, а переписка пригодится в споре. Оставайтесь там.")
RUSH = ("Торопит", "Спешка мешает проверить. Честный продавец подождёт до вечера.")

# Деньги: важны не слова, а условие. Есть речь об оплате, но нет «при встрече», «после проверки», «через Авито» — значит, вперёд.
_PAY = rx(r"оплат", r"\bплатите", r"оплач", r"заплат", r"платеж", r"\bперевод(?!чик|н)", r"\bперевед", r"перечисл", r"\bвзнос", r"реквизит",
          r"депозит", r"\bзалог", r"\bзадат", r"\bаванс", r"\bброн(?:ь|и|ир)", r"забронир", r"\bденьг",
          r"\b(?:за|с|пере)?(?:кин|кид)\w*\s+(?:\d|тысяч|на\s+(?:сбер|карт|тинь|киви|номер))",
          r"\b\d[\d\s]{0,12}(?:к|тыс\w*|т\.?\s?р|р|руб\w*|₽)?\s+(?:сейчас|сразу|вперед)\b")
_PAY_SAFE = rx(r"при\s+(?:личн\w+\s+)?(?:встреч|получен|осмотр|вас|передач|покупк)", r"\bна\s+месте", r"налич", r"наложен", r"лично",
               r"после\s+(?:проверк|осмотр|получен|просмотр)",
               r"когда\s+(?:провер|посмотр|осмотр|приед)", r"(?:через|по)\s+авито", r"авито\s*-?\s*доставк", r"в\s+объявлени",
               r"как\s+удобн",
               r"при\s+(?:заселен|подписан|въезд)", r"после\s+(?:подписан|заселен)", r"брон\w*\s+не\s",
               r"залог\w*\s+(?:\w+\s+){0,2}(?:снят|погаш|закрыт)")
_PAY_NOW = rx(r"(?:сейчас|сразу|вперед|заранее)\b[^.!?\n]{0,40}(?:остальн|остаток)", r"предоплат", r"\bзадат", r"\bаванс", r"\bвзнос",
              r"\b\d[\d\s]{0,12}(?:к|тыс\w*|т\.?\s?р|р|руб\w*|₽)?\s+(?:сейчас|сразу|вперед)\b", r"полов\w+\s+(?:сейчас|сразу|вперед)")
_NO_PAY_NO_DEAL = rx(r"\bбез\s+(?:предоплат|аванс|задатк|оплат|перевод)\w*\s+не\b")
# Показать: «я в отпуске, смотреть с субботы» — нормально, «я в отпуске, вышлю» — нет
_ABSENT = rx(r"в\s+другом\s+город\w*\b(?!\s+не\b)", r"в\s+(?:командировк|отъезд|отпуск)", r"не\s+в\s+город", r"\bна\s+вахт",
             r"\b(?:улет|уех|уезж)\w+", r"за\s+границ",
             r"покаж\w+\s+(?:брат|друг|родствен|знаком|сосед)", r"\bсам\w*\s+(?:я\s+)?(?:сейчас\s+)?в\s+[а-я]{3,}", r"\bживу\s+далеко",
             r"(?:встрет|посмотр|смотр|показа|увид|провер)\w+\s+(?:не\s+(?:смогу|могу|сможе|получ|выйд)|нельзя|невозможно)",
             r"только\s+(?:отправк|доставк|пересыл|почт)")
_SHOWS = rx(r"приезжай", r"подъезжай", r"приходи",
            r"(?:смотреть|посмотреть|проверить|подъехать|забрать|приехать)\s+(?:можно|в\s+любое|сегодня|завтра|с\s)",
            r"можно\s+(?:\w+\s+)?(?:посмотреть|подъехать|приехать|забрать|проверить)", r"встрет(?:имся|иться)", r"при\s+встреч",
            r"покажу")
_LINKS = rx(rf"{_SEND}\w*\s+(?:вам\s+)?(?:ссыл|форм|бланк|заявк)", r"ссылк\w*\s+(?:на|для)\s+(?:оплат|получени|доставк|оформлени)",
            r"по\s+(?:этой\s+)?ссылк",
            r"(?:оформ|сдела|созда)\w*\s+(?:авито\s+)?доставк\w*\s*(?:сам|и\s+(?:пришл|скин|отправ))")
_AWAY = rx(r"what'?s\s?app", r"\bвотс", r"\bватс", r"вацап", r"телеграм", r"\bтелег[уеи]\b", r"telegram", r"\bтг\b",
           r"\bвайбер", r"\bviber\b", r"\bвк\b", r"\bинст[аеу]",
           r"(?:пиш|напиш|скин|пришл|отправ|перейд|переход|давай)\w*\s+(?:\w+\s+){0,3}(?:на|в)\s+(?:почт|мейл|e-?mail|личк)",
           r"ваш\w*\s+(?:e-?mail|почт|мейл)",
           r"\b[\w.+-]{1,64}@[\w-]+\.\w{2,}")
_RUSH = rx(r"много\s+(?:желающ|звон|заявок)", r"больш\w+\s+спрос", r"(?:уже\s+)?(?:забирают|едет\s+покупатель)",
           r"решай(?:те)?\s+(?:быстр|сейчас|скор)",
           r"только\s+сегодня", r"последн\w+\s+(?:день|шанс)", r"очередь\s+из",
           r"кто\s+(?:первый|раньше|быстрее)\s+(?:перев|оплат|скин|кин)",
           r"\bеще\s+(?:\w+\s+){0,2}(?:хотят|хочет|интерес\w+|спрашива\w+)\b")


_ADVANCE = r"(?:предоплат|аванс|задатк|залог|брон)\w*"
_NO_PAY = re.compile(rf"{_ADVANCE}\s+(?:не\s+нуж\w+|никак\w+)|никак\w+\s+{_ADVANCE}", re.I)


def _signs(words: str) -> list[tuple[str, str]]:
    out = []
    words = _NO_PAY.sub(" ", words)
    if affirmed(_PAY_NOW, words) or _NO_PAY_NO_DEAL.search(words) or (affirmed(_PAY, words) and not _PAY_SAFE.search(words)):
        out.append(AHEAD)
    if affirmed(_LINKS, words):
        out.append(OWN_LINK)
    if _ABSENT.search(words.replace("ё", "е")) and not affirmed(_SHOWS, words):
        out.append(UNSEEN)
    if affirmed(_AWAY, words):
        out.append(AWAY)
    if affirmed(_RUSH, words):
        out.append(RUSH)
    return out


@dataclass
class Report:
    level: str = "calm"                                   # danger | caution | calm
    found: list[tuple[str, str]] = field(default_factory=list)      # (что насторожило, что делать)

    @property
    def title(self) -> str:
        return {"danger": "Похоже на обман", "caution": "Есть что насторожило", "calm": "Явных признаков обмана нет"}[self.level]

    @property
    def advice(self) -> str:
        return {"danger": "Не переходите по ссылкам, ничего не платите и не вводите. Пожалуйтесь на объявление.",
                "caution": "Предложите встретиться и проверить товар или оформить Авито Доставку. Честный продавец согласится.",
                "calm": "Это не гарантия: смотрите товар при встрече и платите только после проверки."}[self.level]


def _host(url: str) -> str:
    try:
        host = (urlparse(url if "://" in url else f"https://{url}").hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    if "xn--" in host:
        try:
            host = host.encode().decode("idna")
        except UnicodeError:
            pass
    return host.removeprefix("www.")


def _belongs(host: str, domains: set[str]) -> bool:
    return any(host == d or host.endswith(f".{d}") for d in domains)


def links(text: str) -> list[tuple[str, str]]:
    """[(адрес, вид)]: official, fake — подделка под площадку или доставку, short — короткая, messenger, other."""
    out = []
    for m in _URL.finditer(text or ""):
        url = m.group().rstrip(".,;:!?)»")
        host = _host(url)
        if not host:
            continue
        if _belongs(host, OFFICIAL):
            kind = "official"
        elif _belongs(host, MESSENGERS):
            kind = "messenger"
        elif _belongs(host, SHORT):
            kind = "short"
        elif _belongs(host, REAL_DELIVERY):
            kind = "other"
        elif BAIT.search(host) or BRAND.search(unquote(url).split(host, 1)[-1][:200]):
            kind = "fake"
        else:
            kind = "other"
        out.append((host, kind))
    return out


def fake_link(text: str) -> str:
    """Адрес, который притворяется Авито или Дромом. Пусто — таких нет."""
    return next((host for host, kind in links(text) if kind == "fake" and BRAND.search(host)), "")


def inspect(text: str) -> Report:
    text = (text or "")[:LIMIT]
    r = Report()
    kinds: dict[str, str] = {}
    for host, kind in links(text):
        kinds.setdefault(kind, host)
    # адреса из текста убираем: «drom» в ссылке — это не слова продавца
    words = _URL.sub(" ", text or "")
    danger, caution = [], []
    if "fake" in kinds:
        danger.append((f"Поддельная ссылка: {kinds['fake']}",
                       "Это не Авито, не Дром и не служба доставки. Настоящие адреса — avito.ru и drom.ru. Не открывайте её."))
    danger += [(what, tip) for pattern, what, tip in DANGER if affirmed(pattern, words)]
    if "short" in kinds:
        caution.append((f"Короткая ссылка: {kinds['short']}", "За ней не видно, куда она ведёт. Не открывайте."))
    caution += _signs(words)
    if "messenger" in kinds and AWAY not in caution:
        caution.append(AWAY)
    if "other" in kinds:
        caution.append((f"Ссылка на сторонний сайт: {kinds['other']}", "Для покупки она не нужна. Ничего там не оплачивайте."))
    # деньги вперёд за товар, который нельзя посмотреть, — это уже не «насторожило»
    if danger or sum(sign in caution for sign in (AHEAD, UNSEEN, OWN_LINK)) >= 2 or (OWN_LINK in caution and "short" in kinds):
        r.level = "danger"
    elif caution:
        r.level = "caution"
    r.found = danger + caution
    return r
