"""Обход всего интерфейса бота: нажимаются ВСЕ достижимые кнопки и вводятся тексты во всех режимах ввода.

Для каждого обращения к Telegram проверяется то, на чём настоящий Telegram вернул бы ошибку или что увидит
пользователь: исключения в обработчиках, неотвеченные нажатия (вечные «часики»), длина текста/подписи,
корректность HTML, размер callback_data, ссылки в кнопках.
"""
from __future__ import annotations

import logging
import re
from collections import deque
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import User

from avitobot import sites
from avitobot.app import build_dispatcher
from avitobot.db import repo
from avitobot.monitor.service import Monitor
from avitobot.runtime import Runtime

from .fixtures import DROM_ITEM_PAGE, ITEM_PAGE, card, drom_card, drom_page, search_page
from .test_bot import cb_update, msg_update

ALLOWED_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre", "tg-spoiler",
                "blockquote", "span"}


class _HtmlCheck(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.text_len = 0

    def handle_starttag(self, tag, attrs):
        if tag not in ALLOWED_TAGS:
            self.errors.append(f"тег <{tag}> Telegram не поддерживает")
        if tag == "a" and not dict(attrs).get("href"):
            self.errors.append("<a> без href")
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"лишний/перепутанный </{tag}>, открыты {self.stack}")
        else:
            self.stack.pop()

    def handle_data(self, data):
        self.text_len += len(data)


def check_html(text: str) -> tuple[list[str], int]:
    errors = []
    # «<» и «&» вне тегов/сущностей — Telegram отвечает «can't parse entities»
    for m in re.finditer(r"<(?!/?(?:%s)\b)" % "|".join(map(re.escape, ALLOWED_TAGS)), text):
        errors.append(f"неэкранированный «<» около: {text[max(0, m.start() - 20):m.start() + 20]!r}")
    for m in re.finditer(r"&(?!(?:amp|lt|gt|quot|#\d+|#x[0-9a-f]+);)", text, re.I):
        errors.append(f"неэкранированный «&» около: {text[max(0, m.start() - 20):m.start() + 20]!r}")
    p = _HtmlCheck()
    p.feed(text)
    p.close()
    if p.stack:
        errors.append(f"незакрытые теги {p.stack}")
    return errors + p.errors, p.text_len


def validate_call(name: str, params: dict) -> list[str]:
    problems = []
    for field, limit in (("text", 4096), ("caption", 1024)):
        if field in params and params[field] is not None:
            errs, length = check_html(params[field])
            problems += [f"{name}.{field}: {e}" for e in errs]
            if length > limit:
                problems.append(f"{name}.{field}: длина {length} > {limit}")
            if not params[field].strip() and name != "AnswerCallbackQuery":
                problems.append(f"{name}.{field}: пустой текст")
    if name == "AnswerCallbackQuery" and len(params.get("text") or "") > 200:
        problems.append(f"ответ на нажатие длиннее 200 символов: {params['text'][:60]}…")
    markup = params.get("reply_markup") or {}
    for row in markup.get("inline_keyboard", []):
        for b in row:
            if not b.get("text", "").strip():
                problems.append(f"{name}: кнопка без текста")
            data = b.get("callback_data")
            if data is not None and len(data.encode()) > 64:
                problems.append(f"{name}: callback_data длиннее 64 байт: {data}")
            if b.get("url") and not re.match(r"https?://\S+$", b["url"]):
                problems.append(f"{name}: плохая ссылка в кнопке {b['url']!r}")
            copy = b.get("copy_text")
            if copy and len(copy.get("text", "")) > 256:
                problems.append(f"{name}: copy_text длиннее 256")
    return problems


class CrawlFetcher:
    """Любой адрес Авито/Дрома отдаёт правдоподобную страницу — чтобы проверка шла по всем веткам."""

    def __init__(self) -> None:
        self.mode = "fake"
        self.stats = {"requests": 0, "ok": 0, "blocked": 0, "errors": 0, "browser": 0, "cache": 0}
        self.last_error = ""
        self.last: dict = {}
        self.roomy = True
        self.browser = SimpleNamespace(available=None)
        self.round = 0

        class _Pool:
            def summary(self):
                return ["🟢 без прокси"]
        self.pool = _Pool()

    async def get(self, url: str, use_cache: bool = True, patient: bool = False) -> str:
        site, kind = sites.classify(url)
        if kind == "item":
            return DROM_ITEM_PAGE if site == "drom" else ITEM_PAGE
        n = self.round
        if site == "drom":
            return drom_page([drom_card(str(50_000_000 + i), f"Toyota Camry, {2010 + i}", 1_500_000 + i * 50_000,
                                        ["2.5 л", "бензин", "АКПП", f"{100 - i} тыс. км"]) for i in range(n, n + 9)]
                             + [drom_card("59999999", "Toyota Camry, 2015", 1_200_000, ["битый, не на ходу"])])
        return search_page([card(str(4_000_000_000 + i), f"iPhone 13 <{i}> & Pro", 40_000 + i * 1000,
                                 f"Описание {i} — состояние <отличное> & без торга", seller_id=f"user{i:08d}") for i in range(n, n + 9)]
                           + [card("4999999999", "Чехол для iPhone 13", 900)])

    async def test_proxy(self, proxy, url=""):
        return True, "ok"

    def set_proxies(self, p):
        pass

    def set_mode(self, m):
        pass

    async def close(self):
        pass


TEXT_SAMPLES = {
    "Wiz:active": {"query": ["iphone 13"], "city": ["Нижний Новгород"], "price": ["ерунда", "10к-50000"],
                   "brand": ["тойота"], "model": ["Land Cruiser Prado"], "year": ["когда-то", "2015-2020"],
                   "confirm": ["Моё <название> & ещё"], "extras": ["витрина, <скол>"],
                   "car": ["космолёт", "автомат, пробег до 120к"], "*": ["что-то"]},
    "EditSearch:price": ["абв", "до 30к"], "EditSearch:words_in": ["pro, max"], "EditSearch:words_out": ["+копия, <б>"],
    "EditSearch:rename": ["Новое <имя> & ко"], "SettingsForm:signature": ["Яков <3"],
    "SettingsForm:template": ["Ок", "Можно сегодня вечером посмотреть?"], "ProfileForm:city": ["Атлантида", "Казань"],
    "ProfileForm:stop": ["витрина, <реплика>"], "AdminForm:proxies": ["мусор", "1.2.3.4:8000:user:pass"],
    "AdminForm:broadcast": ["Привет всем <b>!"], "PriceForm:query": ["https://www.avito.ru/x", "iphone <13>"],
    "DealForm:note": ["Иван <8-900> & в 19:00"], "DealForm:target": ["ерунда", "9 млн", "20к"],
}

# опасные кнопки — в самый конец очереди, чтобы не обрубить обход раньше времени
LATE = ("delok", "pxclr", ":ua:", ":uban:", ":uadm:", "wz:cancel", "invoff", "tpldel", "dl:del", "ad:ban")


@pytest.fixture
def crawl_cfg(tmp_path):
    from avitobot.config import Settings
    return Settings(BOT_TOKEN="42:TEST", DATA_DIR=str(tmp_path), REQUEST_GAP=0, MIN_INTERVAL=60,
                    DEFAULT_INTERVAL=300, _env_file=None)


@pytest.mark.parametrize("site", ["avito", "drom"])       # две половины интерфейса — чтобы тесты шли параллельно
async def test_crawl_every_button(db, bot, fake_session, crawl_cfg, caplog, site):
    caplog.set_level(logging.ERROR)
    fetcher = CrawlFetcher()
    monitor = Monitor(bot, fetcher, crawl_cfg)
    rt = Runtime(crawl_cfg)
    await rt.load()
    dp = build_dispatcher(crawl_cfg, monitor, rt)
    s = fake_session
    problems: list[str] = []
    key = StorageKey(bot_id=42, chat_id=1, user_id=1)
    seen: set[str] = set()
    queue: deque[str] = deque()
    late: deque[str] = deque()
    families: dict[str, int] = {}
    pressed = 0

    def harvest(start: int) -> None:
        for name, params in s.calls[start:]:
            problems.extend(validate_call(name, params))
            for row in (params.get("reply_markup") or {}).get("inline_keyboard", []):
                for b in row:
                    data = b.get("callback_data")
                    if not data or data in seen:
                        continue
                    seen.add(data)
                    family = ":".join(data.split(":")[:2])
                    families[family] = families.get(family, 0) + 1
                    if data.startswith("qs:"):    # комбинаций галочек тысячи: 40 на первых трёх объявлениях, дальше по 6
                        cards = sum(1 for f in families if f.startswith("qs:"))
                        if families[family] > (40 if cards <= 3 else 6):
                            continue
                    (late if any(x in data for x in LATE) else queue).append(data)

    async def feed(update, label: str) -> None:
        start = len(s.calls)
        await dp.feed_update(bot, update)
        if update.callback_query and not any(n == "AnswerCallbackQuery" for n, _ in s.calls[start:]):
            problems.append(f"нажатие без ответа (вечные «часики»): {label}")
        for rec in caplog.records:
            problems.append(f"ошибка при «{label}»: {rec.getMessage()[:300]}")
        caplog.clear()
        harvest(start)
        await answer_prompts(label)

    async def answer_prompts(label: str) -> None:
        state = await dp.storage.get_state(key)
        if not state:
            return
        samples = TEXT_SAMPLES.get(state)
        if isinstance(samples, dict):
            step = (await dp.storage.get_data(key)).get("step", "*")
            samples = samples.get(step, samples["*"])
        for text in samples or []:
            if await dp.storage.get_state(key) != state:
                break
            start = len(s.calls)
            await dp.feed_update(bot, msg_update(text))
            for rec in caplog.records:
                problems.append(f"ошибка при вводе «{text}» ({state} после {label}): {rec.getMessage()[:300]}")
            caplog.clear()
            harvest(start)

    # точки входа: все команды, кнопки меню, ссылки, мастер для обеих площадок
    common = ["/start", "/help", "/new", "/searches", "/favorites", "/digest", "/cancel", "💬 Разобрать объявление"]
    entries = {
        "avito": common + ["/settings", "/status", "/admin", "/users", "/allow 77", "/deny 77", "/allow abc", "⭐ Избранное",
                           "📊 Статус", "❓ Помощь", "🏠 Главное", "/home", "/app", "/price iphone 13", "💹 Сколько стоит?",
                           "просто <текст> & без ссылки", "как дела?",
                           "https://www.avito.ru/moskva/telefony?q=iphone+13",
                           "https://www.avito.ru/moskva/telefony/iphone_13_4012345678", "https://example.com/не-авито",
                           "/new iphone 13 pro до 50к в казани"],
        "drom": common + ["https://auto.drom.ru/region77/toyota/camry/",
                          "https://moscow.drom.ru/toyota/camry/51234567.html", "камри от 2018 до 2 млн новосиб <150>"],
    }[site]
    for text in entries:
        await feed(msg_update(text), text)

    # создаём отслеживания мастером, чтобы было что открывать
    seq = {"avito": ["/new", "wz:site:avito", "wz:cat:1"], "drom": ["/new", "wz:site:drom", "wz:brand:1"]}[site]
    for step in seq:
        await feed(msg_update(step) if step.startswith("/") else cb_update(step), step)
    for _ in range(9):
        if await dp.storage.get_state(key) is None:
            break
        await feed(cb_update("wz:next:"), "wz:next")
    await feed(cb_update("wz:save:"), "wz:save")
    assert await repo.count_searches(1) >= 2

    # новые объявления → карточки с кнопками «вопросы продавцу», избранное, скрыть…
    for search in await repo.list_searches(1):
        fetcher.round = 3
        start = len(s.calls)
        await monitor.check(await repo.get_search(search.id))
        harvest(start)
    # заявка постороннего — у админа появляются кнопки «Пустить / Отклонить»
    await feed(msg_update("/start", user=User(id=555, is_bot=False, first_name="<Гость> & Co")), "stranger")

    while (queue or late) and pressed < 2500:
        data = queue.popleft() if queue else late.popleft()
        pressed += 1
        await feed(cb_update(data), data)

    # второй проход: экраны, которые появляются только после действий (избранное, новые карточки)
    for text in ("/home", "/favorites", "/searches", "/digest", *(("/settings", "/status", "/admin") if site == "avito" else ())):
        await feed(msg_update(text), text)
    await feed(cb_update("sl:list:0"), "sl:list")
    while (queue or late) and pressed < 3000:
        data = queue.popleft() if queue else late.popleft()
        pressed += 1
        await feed(cb_update(data), data)

    unique = list(dict.fromkeys(problems))
    print(f"\nНажато кнопок: {pressed}, уникальных callback: {len(seen)}, вызовов Telegram: {len(s.calls)}")
    prefixes: dict[str, int] = {}
    for d in seen:
        prefixes[":".join(d.split(":")[:2])] = prefixes.get(":".join(d.split(":")[:2]), 0) + 1
    print(sorted(prefixes.items()))
    assert not unique, f"Найдено проблем: {len(unique)}\n" + "\n".join(unique[:60])
    assert pressed > 150, f"Обход слишком короткий: {pressed} нажатий"
