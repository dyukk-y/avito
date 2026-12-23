"""Действия пользователя, одинаковые в чате и в приложении: создать, изменить, проверить, открыть, оценить.

Здесь нет ни Telegram, ни веба — только «что сделать». Как показать результат, решают обработчики бота и API приложения.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import prefs as P
from . import sites
from .analysis import junk as J
from .analysis.junk import fingerprint
from .analysis.price import PriceStats, compute_stats
from .analysis.questions import build_questions
from .analysis.text import analyze
from .avito import urls as av
from .avito.parser import BlockedError, Listing
from .bot import quick
from .bot import wizard_logic as W
from .config import Settings
from .db import repo
from .db.models import Favorite, Item, Search, User
from .monitor.filters import parse_words
from .monitor.judge import JUNK_MARK, Judge, Verdict
from .monitor.service import CheckResult, Monitor
from .runtime import Runtime

log = logging.getLogger(__name__)
WORDS_LIMIT = 500


class LimitError(Exception):
    """Больше отслеживаний создать нельзя."""


# ------------------------------------------------------------------ черновик → отслеживание

def soon():
    """Первую проверку запускаем сами; планировщик подхватит, только если бот в этот момент перезапустят."""
    return repo.utcnow() + timedelta(minutes=2)


def profile_junk(d: dict, user: User, settings: Settings) -> None:
    site = d.get("site") or "avito"
    rules = set(P.site_prefs(user, site, settings)["junk"])
    d["_junk_profile"] = J.LEVEL_TITLES[J.level_of(site, rules)]
    d["_junk_rules"] = sorted(rules)


def apply_profile(d: dict, user: User, rt: Runtime, site: str) -> dict:
    """Черновик с личными настройками площадки: интервал, звук, город — если пользователь не указал свои."""
    p = P.site_prefs(user, site, rt.settings)
    out = {**W.new_draft(max(int(p["interval"]), rt.min_interval)), "silent": bool(p["silent"]),
           "loud_good": bool(p["loud_good"]), **d, "site": site}
    key = "region" if site == "drom" else "city"
    if key not in out and p["city"] is not None:
        out[key] = (int(p["city"]) or None) if site == "drom" else p["city"]
        out["_city_from_profile"] = True
    profile_junk(out, user, rt.settings)
    return out


def draft_from_text(text: str, user: User, rt: Runtime) -> dict | None:
    """«камри от 2018 до 2 млн новосиб» → готовый черновик с личными настройками. None — искать нечего."""
    d = quick.parse(text)
    if d is None:
        return None
    d = apply_profile(d, user, rt, d["site"])
    if d["site"] == "drom":
        d.setdefault("region", None)
    else:
        d.setdefault("city", av.ALL_RUSSIA)
    return d


def effective_rules(d: dict) -> set[str]:
    """Какие правила шлака будут работать у этого отслеживания."""
    lvl = d.get("junk") or ""
    if lvl in J.LEVELS:
        return J.preset(d.get("site") or "avito", lvl)
    return set((d.get("junk_rules") if lvl == "custom" else d.get("_junk_rules")) or [])


def load_filters(d: dict, search: Search) -> None:
    """Фильтры отслеживания → черновик: слова, правила шлака, порог оценки. Без этого «Сохранить» стёрло бы их."""
    d["stop"] = [k for k in d.get("stop", []) if k in W.STOP_PRESETS]
    d["own_stop"] = W.split_exclude(search.exclude_words or "", d["stop"])
    d["include"] = search.include_words or ""
    d["min_score"] = search.min_score or 0
    own = P.own_rules(search)
    d.pop("junk", None)
    d.pop("junk_rules", None)
    if own is not None:
        d["junk"] = J.level_of(search.site or "avito", own)
        if d["junk"] == "custom":
            d["junk_rules"] = sorted(own)


def draft_of(s: Search) -> dict:
    """Отслеживание → черновик, который можно править и сохранить обратно."""
    d = W.from_json(s.spec) or {"site": s.site, "manual_url": s.url, "stop": []}
    d.update(pmin=s.min_price, pmax=s.max_price, interval=s.interval, below=s.below_market, silent=s.silent, loud_good=s.loud_good,
             car=W.from_json(s.car_filters))
    load_filters(d, s)
    return d


def draft_fields(d: dict) -> dict:
    """Поля отслеживания в базе."""
    site = d.get("site") or "avito"
    lvl = d.get("junk") or ""
    junk = ""
    if lvl in J.LEVELS:
        junk = P.dump_rules(J.preset(site, lvl), site)
    elif lvl == "custom":
        junk = P.dump_rules(set(d.get("junk_rules") or []), site)
    car = W.car_filters(d)
    return dict(url=W.build_url(d), name=W.default_name(d), spec="" if d.get("manual_url") else W.to_json(d),
                min_price=d.get("pmin"), max_price=d.get("pmax"), include_words=(d.get("include") or "")[:WORDS_LIMIT],
                exclude_words=W.exclude_words(d), below_market=d.get("below", 0), min_score=d.get("min_score", 0),
                silent=bool(d.get("silent")), loud_good=bool(d.get("loud_good")), car_filters=W.to_json(car) if car else "", junk=junk)


async def create_searches(user: User, d: dict, rt: Runtime) -> list[tuple[Search, dict]]:
    """Создаёт отслеживание, а для машины «на обеих площадках» — два. Проверку не запускает."""
    drafts = [d]
    if d.get("_both") and quick.is_car_draft(d):
        twin = quick.to_drom(d) if d.get("site") == "avito" else quick.to_avito(d)
        twin.pop("name", None)
        drafts.append(twin)
    if await repo.count_searches(user.id) + len(drafts) > rt.max_searches and not rt.is_admin(user.id):
        raise LimitError(rt.max_searches)
    out = []
    for draft in drafts:
        f = draft_fields(draft)
        interval = max(int(draft.get("interval") or 300), rt.min_interval)
        search = await repo.create_search(user.id, f.pop("name"), f.pop("url"), interval, site=draft.get("site", "avito"),
                                          next_check_at=soon(), **f)
        out.append((search, draft))
    return out


async def update_from_draft(old: Search, d: dict) -> bool:
    """Сохраняет правку. True — изменилась сама выдача: её надо запомнить заново (см. first_check)."""
    fields = draft_fields(d)
    changed = old.url != fields["url"]
    if changed:
        fields.update(initialized=False, is_active=True, error_streak=0, last_error="", next_check_at=soon())
    await repo.update_search(old.id, interval=d.get("interval", old.interval), **fields)
    return changed


async def first_check(search_id: int, d: dict, monitor: Monitor) -> CheckResult:
    """Первая проверка сразу после сохранения. Дром не знает такой модели — ищем по марке и фильтруем по названию."""
    res = await monitor.check_now(search_id, quiet=True, wait=90)
    if not res.ok and d.get("site") == "drom" and d.get("model") and "404" in res.error:
        d2 = W.add_fallback(d)
        await repo.update_search(search_id, url=W.build_url(d2), is_active=True, error_streak=0, last_error="",
                                 include_words=d2["include"][:WORDS_LIMIT], spec=W.to_json(d2))
        res = await monitor.check_now(search_id, quiet=True, wait=90)
    return res


# ------------------------------------------------------------------ правка отслеживания

async def apply_price(s: Search, lo: int | None, hi: int | None) -> bool:
    """Цена — и фильтр, и (для отслеживаний из мастера) параметр самой выдачи. True — выдача изменилась."""
    fields: dict = {"min_price": lo, "max_price": hi}
    spec = W.from_json(s.spec)
    if spec:
        renamed = W.auto_name({**spec, "pmin": s.min_price, "pmax": s.max_price}, s.name)
        spec.pop("name", None)
        spec.update(pmin=lo, pmax=hi)
        if renamed:
            fields["name"] = W.default_name(spec)
        url = W.build_url(spec)
        fields["spec"] = json.dumps(spec, ensure_ascii=False)
        if url != s.url:
            fields.update(url=url, initialized=False, next_check_at=soon())
    await repo.update_search(s.id, **fields)
    return "url" in fields


async def set_exact(s: Search, value: bool) -> bool:
    """📐 «Только эта версия» — есть смысл, только когда известен запрос."""
    spec = P.search_spec(s)
    if not spec.get("query"):
        return False
    spec["exact"] = value
    await repo.update_search(s.id, spec=json.dumps(spec, ensure_ascii=False))
    return True


def can_exact(s: Search) -> bool:
    spec = P.search_spec(s)
    return bool(spec.get("query")) and spec.get("cat") != "avtomobili"


async def set_running(s: Search, run: bool) -> None:
    fields: dict = {"is_active": run}
    if run and not s.is_active:
        fields.update(next_check_at=repo.utcnow(), error_streak=0)
    await repo.update_search(s.id, **fields)


async def only_cheaper(s: Search, price: int) -> None:
    """«Дорого»: присылать только дешевле этого. Меняется фильтр бота, саму выдачу не перезапускаем."""
    await repo.update_search(s.id, max_price=max(1, price - 1))


async def add_stop_word(s: Search, word: str) -> None:
    new = f'"{word}"' if len(word) <= 4 else word
    current = parse_words(s.exclude_words)
    if new not in current:
        await repo.update_search(s.id, exclude_words=join_words([*current, new]))


def join_words(words: list[str]) -> str:
    """Список слов → строка для базы; обрезаем по границе слова, а не посередине."""
    out = ""
    for w in dict.fromkeys(words):
        if len(out) + len(w) + 2 > WORDS_LIMIT:
            break
        out += (", " if out else "") + w
    return out


def merge_words(old: str | None, text: str, reset: bool = False) -> str:
    """«+слово» дополняет список, обычный ввод заменяет его."""
    if reset:
        return ""
    words = parse_words(text.lstrip("+"))
    if text.startswith("+"):
        words = [*parse_words(old), *words]
    return join_words(words)


# ------------------------------------------------------------------ объявление

async def ensure_full(item: Item, monitor: Monitor, refresh: bool = False) -> tuple[Item, str]:
    """Догружает страницу объявления (полное описание, характеристики). Возвращает (item, ошибка).

    refresh — если читали давно, перечитать: цена могла измениться, а товар — уйти."""
    again = item.is_full
    if again and not (refresh and repo.is_stale(item) and item.skip_reason != repo.GONE):
        return item, ""
    site = "Дром" if item.item_id.startswith("d") else "Авито"
    instead = f"показываю, что видел {_ago(item.full_at or item.first_seen)}" if again else "разбор по карточке из выдачи"
    try:
        full = await asyncio.wait_for(monitor.load_full(item.url, patient=again), timeout=60)
    except BlockedError:
        return item, f"{site} временно ограничил доступ — {instead}"
    except LookupError:
        await repo.update_item(item.id, skip_reason=repo.GONE)
        return await _reload(item), "Объявление, похоже, снято с публикации"
    except Exception as exc:
        log.info("Не удалось догрузить %s: %s", item.url, exc)
        return item, f"Не удалось открыть объявление — {instead}"
    if full and (full.description or full.params or full.closed):         # пустая страница прочитанного не затирает
        if full.price and item.price and full.price != item.price:
            await repo.add_price_point(item.item_id, full.price)
        if not full.closed or not again:
            await repo.save_full_item(item.id, full)
        if full.closed:
            await repo.update_item(item.id, skip_reason=repo.GONE)
            return await _reload(item), "Объявление снято с публикации"
    return await _reload(item), ""


async def _reload(item: Item) -> Item:
    row = await repo.get_item(item.id)
    return row[0] if row else item


def _ago(at: datetime) -> str:
    hours = int((repo.utcnow() - at).total_seconds() // 3600)
    return "недавно" if hours < 1 else f"{hours} ч назад" if hours < 48 else f"{hours // 24} дн. назад"


async def question_set(item: Item, search: Search, user: User):
    """(объявление, разбор, вопросы, маска отмеченных)."""
    listing = repo.item_to_listing(item)
    analysis = analyze(listing, search.url or listing.url)
    custom = [(t.id, t.text) for t in await repo.list_templates(user.id)]
    prepared, mask = build_questions(listing, analysis, custom)
    return listing, analysis, prepared, mask


async def open_link(user: User, url: str, monitor: Monitor) -> tuple[Item, Listing, str]:
    """Объявление по присланной ссылке: (запись в базе, данные, предупреждение)."""
    site = sites.site_of(url) or "avito"
    url = sites.normalize_item(site, url)
    warn = ""
    listing: Listing | None = None
    try:
        listing = await asyncio.wait_for(monitor.load_full(url), timeout=60)
    except BlockedError:
        warn = f"{'Дром' if site == 'drom' else 'Авито'} временно ограничил доступ, поэтому разбор только по ссылке."
    except LookupError:
        warn = "Объявление не найдено — возможно, оно снято с публикации."
    except Exception as exc:
        log.info("Ошибка загрузки %s: %s", url, exc)
        warn = "Не удалось открыть объявление, поэтому разбор только по ссылке."
    if listing is None or not listing.item_id:
        item_id = sites.item_id(site, url) or "0"
        if site == "drom":
            segs = [x for x in url.split("/") if x][-3:-1]
            title = " ".join(x.replace("_", " ").title() for x in segs) or "Автомобиль"
        else:
            title = url.rstrip("/").split("/")[-1].rsplit("_", 1)[0].replace("_", " ").capitalize() or "Объявление"
        listing = Listing(item_id=item_id, title=title, url=url, site=site)
    return await repo.upsert_link_item(user.id, listing), listing, warn


async def judge_for(item: Item, search: Search, user: User, settings: Settings) -> Judge:
    """Кто знает цены похожих: для объявления по ссылке — отслеживание, в выдаче которого оно тоже есть."""
    source = search
    if search.kind != "search":
        source = await repo.find_in_searches(user.id, item.item_id) or search
    return await Judge.build(source, user, settings, [item.item_id])


async def deal_context(user: User, f: Favorite) -> tuple[Listing, str, tuple[Item, Search] | None]:
    """Что известно о товаре сделки: (данные, категория, запись в базе). Из базы его могли уже вычистить — тогда по названию."""
    row = (await repo.items_by_ids(user.id, [f.item_id])).get(f.item_id)
    site = "drom" if f.item_id.startswith("d") else "avito"
    listing = repo.item_to_listing(row[0]) if row else Listing(f.item_id, f.title, f.url, f.price, site=site)
    return listing, analyze(listing, (row[1].url if row else "") or listing.url).category, row


def looked_keys(f: Favorite) -> list[str]:
    return [k for k in (f.looked or "").split(",") if k]


@dataclass
class Purchase:
    """Итог сделки: сколько вышло сэкономить и что теперь можно не искать."""
    saved: int = 0
    versus: str = ""               # с чем сравнили
    searches: list[Search] = field(default_factory=list)


async def purchase(user: User, f: Favorite, settings: Settings) -> Purchase:
    out = Purchase(searches=await repo.searches_with(user.id, f.item_id))
    if not f.price:
        return out
    row = (await repo.items_by_ids(user.id, [f.item_id])).get(f.item_id)
    if row:
        m = (await judge_for(*row, user, settings)).market(repo.item_to_listing(row[0]))
        if m and m.similar and m.stats.median > f.price:
            out.saved, out.versus = m.stats.median - f.price, "чем обычно просят за такой же"
    if not out.saved and f.first_price and f.first_price > f.price:
        out.saved, out.versus = f.first_price - f.price, "чем просили сначала"
    return out


def days_seen(item: Item) -> int:
    return max(0, (repo.utcnow() - item.first_seen).days) if item.first_seen else 0


# ------------------------------------------------------------------ 💹 сколько это стоит

@dataclass
class Estimate:
    """Что сейчас продают по запросу — без создания отслеживания."""
    name: str
    url: str
    total: int = 0
    passed: int = 0
    reasons: dict[str, int] = field(default_factory=dict)
    stats: PriceStats | None = None
    prices: list[int] = field(default_factory=list)
    best: list[tuple[Listing, Verdict]] = field(default_factory=list)
    empty: bool = False              # сайт сам сказал, что ничего не найдено


async def estimate(d: dict, user: User, monitor: Monitor, limit: int = 6) -> Estimate:
    """Открывает выдачу по черновику и показывает цены, отсев и лучшее. Ошибки загрузки — исключениями."""
    site = d.get("site") or "avito"
    try:
        html = await monitor.fetcher.get(W.build_url(d))
    except LookupError:
        if site != "drom" or not d.get("model"):
            raise
        d = W.add_fallback(d)
        html = await monitor.fetcher.get(W.build_url(d))
    listings = sites.parse_search(site, html)
    f = draft_fields(d)
    search = Search(id=0, user_id=user.id, site=site, kind="search", **f)
    judge = await Judge.build(search, user, monitor.settings, [l.item_id for l in listings])
    judge.learn_prices(listings)
    out = Estimate(f["name"], f["url"], total=len(listings), empty=not listings and sites.says_empty(html))
    good: list[tuple[Listing, Verdict]] = []
    clean: list[int] = []
    for l in listings:
        v = judge.judge(l, check_words=not judge.defer_words, check_age=False)
        judge.ctx.seen_fp.add(fingerprint(l))
        if l.price and not v.reason.startswith(JUNK_MARK):
            clean.append(l.price)
        if v.ok:
            good.append((l, v))
        else:
            out.reasons[v.reason] = out.reasons.get(v.reason, 0) + 1
    out.passed = len(good)
    out.reasons = dict(sorted(out.reasons.items(), key=lambda x: -x[1]))
    out.stats = compute_stats(clean, 5)
    out.prices = sorted(clean)
    good.sort(key=lambda x: -(x[1].score.value if x[1].score else 0))
    out.best = good[:limit]
    return out


# ------------------------------------------------------------------ 📄 таблица

async def export_csv(search: Search, user: User, monitor: Monitor) -> bytes:
    """Все объявления отслеживания таблицей — открывается в Excel двойным щелчком."""
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Найдено", "Название", "Цена", "Первая цена", "% к похожим", "Оценка", "Характеристики", "Адрес", "Продавец",
                "Отсеяно", "Ссылка"])
    for c in await monitor.shelf.cards(search, user):
        seen = c.first_seen.replace(tzinfo=timezone.utc).astimezone(monitor.settings.tz)
        w.writerow([_cell(x) for x in (seen.strftime("%d.%m.%Y %H:%M"), c.title, c.price or "", c.first_price or "",
                                       "" if c.diff is None else c.diff, c.score, c.specs, c.address, c.seller_type,
                                       c.reason.removeprefix(JUNK_MARK).strip(), c.url)])
    return out.getvalue().encode("utf-8-sig")


def csv_name(s: Search) -> str:
    return (re.sub(r"[^\w-]+", "_", s.name).strip("_")[:40] or "avito") + ".csv"


def _cell(value) -> str | int:
    """Название «=ССЫЛКА(...)» Excel выполнил бы как формулу — экранируем."""
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t") else value
