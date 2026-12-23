"""💡 Советчик: замечает, что отслеживание молчит или заваливает сообщениями, и предлагает поправку одной кнопкой.

Обещания проверены, а не придуманы: каждую поправку прогоняем через фильтры на объявлениях последних дней и говорим,
сколько из них пришло бы. Советуем редко: одному человеку не чаще раза в сутки, про одно отслеживание — раз в две недели.
"""
from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone

from . import actions as A
from .advice import BEFORE, REPEAT, Advice, Fix, can_undo, current, mark, now, stored
from .analysis.junk import RULES
from .avito import urls as av
from .bot import wizard_logic as W
from .db import repo
from .db.models import Item, Search, User
from .monitor.filters import parse_words
from .monitor.judge import JUNK_MARK, Judge
from .prefs import dump_rules, search_rules, search_spec

SILENT_AFTER = timedelta(days=3)
EMPTY_AFTER = timedelta(days=4)
NOISY_PER_DAY = 25
MIN_REJECTED = 5
SAMPLE = 150                       # столько последних объявлений хватает, чтобы оценить поправку
MARKET_STEPS, SCORE_STEPS = (30, 20, 10, 0), (80, 65, 50, 0)
# Правила, которые бывают слишком строгими. Мошенников, копии, краденое и сломанное пропускать не предлагаем никогда
SOFT_RULES = {"shops": "магазины", "relevance": "другие названия", "variant": "другие версии", "dealers": "автосалоны",
              "auction": "машины под заказ", "rhd": "правый руль", "nophoto": "объявления без фото"}


# ------------------------------------------------------------------ размышление

async def _save(s: Search, **fields) -> None:
    await repo.update_search(s.id, advice=json.dumps({**stored(s), **fields}, ensure_ascii=False))


def _began(s: Search) -> datetime:
    """С какого момента отслеживание работает в нынешнем виде."""
    d = stored(s)
    applied = datetime.fromtimestamp(d["done"], timezone.utc).replace(tzinfo=None) if d.get("done") else None
    return max(x for x in (s.created_at, s.scope_at, applied) if x is not None)


async def think(s: Search, user: User, settings) -> Advice | None:
    today = repo.utcnow()
    age = today - _began(s)
    worked = timedelta(seconds=s.checks * s.interval)            # бот мог быть выключен — тогда тишина ни о чём не говорит
    healthy = s.is_active and s.initialized and not s.error_streak and not s.last_error
    if s.kind != "search" or not healthy or age < timedelta(days=2) or worked < timedelta(days=1.5):
        return None
    lately = await repo.items_seen(s.id, max(today - EMPTY_AFTER, _began(s) + timedelta(minutes=10)))
    since = max(today - SILENT_AFTER, _began(s))
    items = [i for i in lately if i.first_seen >= since]
    sent = [i for i in items if i.notified]
    if len(sent) >= NOISY_PER_DAY * 2:
        return await _noisy(s, user, settings, sent, max(1.0, (today - since).total_seconds() / 86400))
    if sent or age < SILENT_AFTER:
        return None
    rejected = [i for i in items if i.skip_reason and i.skip_reason not in (repo.GONE, repo.RESERVED, repo.RESTORED)]
    if len(rejected) >= MIN_REJECTED:
        return await _silent(s, user, settings, rejected)
    return _empty(s) if not lately and age >= EMPTY_AFTER and s.last_count < 15 else None


async def _count(judge: Judge, items: list[Item]) -> int:
    return await asyncio.to_thread(lambda: sum(1 for i in items if judge.recheck(i).ok))


def _trial(judge: Judge, rules: set[str] | None = None, include: list[str] | None = None, exclude: list[str] | None = None,
           **fields) -> Judge:
    """Тот же судья с одной поправкой."""
    columns = {c.name: getattr(judge.search, c.name) for c in Search.__table__.columns}
    return replace(judge, search=Search(**{**columns, **fields}), rules=judge.rules if rules is None else rules,
                   include=judge.include if include is None else include, exclude=judge.exclude if exclude is None else exclude)


async def _silent(s: Search, user: User, settings, rejected: list[Item]) -> Advice | None:
    judge = await Judge.build(s, user, settings, [i.item_id for i in rejected[:SAMPLE]])
    # «старое» и тому подобное по записи в базе не увидеть: берём только то, что и сейчас не проходит
    verdicts = await asyncio.to_thread(lambda: [(i, judge.recheck(i)) for i in rejected[:SAMPLE]])
    items = [i for i, v in verdicts if not v.ok]
    why = Counter(v.reason for _, v in verdicts if not v.ok)
    if len(items) < MIN_REJECTED:
        return None
    fixes: list[tuple[int, Fix]] = []

    async def looser(do: str, v: str | int, label: str, trial: Judge) -> bool:
        n = await _count(trial, items)
        if n > 1:
            fixes.append((n, Fix(do, v, label, f"пришло бы {n}")))
        return n > 1

    for key, what in SOFT_RULES.items():
        if key in judge.rules and why[f"{JUNK_MARK} {RULES[key].reason}"] > 1:
            await looser("rule_off", key, f"Присылать и {what}", _trial(judge, rules=judge.rules - {key}))
    if s.below_market and why["не дешевле рынка"] > 1:
        for step in (x for x in MARKET_STEPS if x < s.below_market):
            if await looser("market", step, f"Дешевле рынка хотя бы на {step}%" if step else "Не только дешевле рынка",
                            _trial(judge, below_market=step)):
                break
    if s.min_score and why[f"оценка ниже {s.min_score}"] > 1:
        for step in (x for x in SCORE_STEPS if x < s.min_score):
            if await looser("score", step, f"Оценка от {step}" if step else "С любой оценкой", _trial(judge, min_score=step)):
                break
    own_stop = parse_words(s.exclude_words)
    for reason, n in why.most_common():
        word = reason.removeprefix("стоп-слово «").removesuffix("»")
        if n > 1 and reason != word and word in own_stop:
            others = [w for w in judge.exclude if w != word]
            await looser("word_off", word, f"Убрать стоп-слово «{word[:18]}»", _trial(judge, exclude=others))
            break
    if s.include_words and why["нет нужных слов"] > 1:
        await looser("words_clear", "", "Не требовать нужные слова", _trial(judge, include=[]))
    if s.max_price and why["цена выше диапазона"] > 1:
        for step in (1.1, 1.2, 1.3):
            top = _round(s.max_price * step)
            if await looser("price", top, f"Цена до {W.short_money(top)}", _trial(judge, max_price=top)):
                break
    if not fixes:
        return None
    fixes.sort(key=lambda x: -x[0])
    top = ", ".join(f"{_plain(r)} ({n})" for r, n in why.most_common(2))
    return Advice("silent", "Молчит уже три дня", f"Новых объявлений за это время было {len(rejected)}, но все отсеялись. "
                  f"Чаще всего: {top}.", [f for _, f in fixes[:2]])


async def _noisy(s: Search, user: User, settings, sent: list[Item], days: float) -> Advice | None:
    items = sent[:SAMPLE]
    per_day = round(len(sent) / days)
    judge = await Judge.build(s, user, settings, [i.item_id for i in items])
    base = await _count(judge, items)
    fixes: list[Fix] = []

    async def tighter(fix: Fix, trial: Judge) -> bool:
        n = await _count(trial, items)
        good = 1 < n <= base * 0.6
        if good:
            fixes.append(replace(fix, effect=f"около {max(1, round(per_day * n / len(items)))} в день"))
        return good

    if "shops" in RULES and "shops" not in judge.rules and s.site != "drom":
        await tighter(Fix("rule_on", "shops", "Без магазинов и перекупов"), _trial(judge, rules=judge.rules | {"shops"}))
    for step in sorted(x for x in MARKET_STEPS if x > s.below_market):
        if await tighter(Fix("market", step, f"Только дешевле рынка на {step}%"), _trial(judge, below_market=step)):
            break
    for step in sorted(x for x in SCORE_STEPS if x > s.min_score):
        if await tighter(Fix("score", step, f"Только с оценкой от {step}"), _trial(judge, min_score=step)):
            break
    fixes = fixes[:2]
    if not s.silent:
        fixes.append(Fix("sound", "good", "Звук только у выгодных"))
    return Advice("noisy", f"Присылает около {per_day} в день", "Среди такого потока легко пропустить хорошее. "
                  "Можно оставить только лучшее.", fixes) if fixes else None


def _empty(s: Search) -> Advice | None:
    fixes = []
    if s.max_price:
        top = _round(s.max_price * 1.15)
        fixes.append(Fix("price", top, f"Цена до {W.short_money(top)}"))
    spec = search_spec(s)
    if spec and (spec.get("region") if s.site == "drom" else spec.get("city") not in (None, "", av.ALL_RUSSIA)):
        fixes.append(Fix("wide", "", "Искать по всей России"))
    if not fixes:
        return None
    where = f"в выдаче всего {s.last_count}" if s.last_count else "выдача пустая"
    return Advice("empty", "Новых объявлений нет четыре дня", f"Запрос получился слишком узким: {where}. Его можно расширить.", fixes)


def _round(value: float) -> int:
    """Круглая цена: 47 300 → 47 500."""
    v = int(value)
    step = 10 ** max(1, len(str(v)) - 2) // 2
    return -(-v // step) * step


def _plain(reason: str) -> str:
    return re.sub(r"\s+", " ", reason.removeprefix(JUNK_MARK)).strip()


# ------------------------------------------------------------------ предложить, применить, вернуть

async def offer(s: Search, user: User, settings) -> Advice | None:
    """Новый совет — или None, если сказать нечего или недавно уже советовали."""
    d = stored(s)
    if d.get("off") or now() - d.get("at", 0) < REPEAT.total_seconds():
        return None
    advice = await think(s, user, settings)
    if advice is None:
        return None
    await _save(s, at=now(), kind=advice.kind, title=advice.title, text=advice.text, fixes=[asdict(f) for f in advice.fixes],
                undo=None, mark=mark(s))
    return advice


async def dismiss(s: Search, forever: bool = False) -> None:
    await _save(s, fixes=[], undo=None, off=forever)


async def apply(s: Search, n: int, user: User, monitor) -> Fix | None:
    """Применяет поправку. None — совет устарел."""
    advice = current(s)
    if advice is None or not 0 <= n < len(advice.fixes):
        return None
    fix, before = advice.fixes[n], {name: getattr(s, name) for name in BEFORE}
    site, moved = s.site or "avito", False
    rules = search_rules(s, user, monitor.settings)
    if fix.do == "rule_off":
        if fix.v == "variant":
            await A.set_exact(s, False)
        await repo.update_search(s.id, junk=dump_rules(rules - {fix.v}, site))
    elif fix.do == "rule_on":
        await repo.update_search(s.id, junk=dump_rules(rules | {fix.v}, site))
    elif fix.do == "market":
        await repo.update_search(s.id, below_market=int(fix.v))
    elif fix.do == "score":
        await repo.update_search(s.id, min_score=int(fix.v))
    elif fix.do == "word_off":
        await repo.update_search(s.id, exclude_words=A.join_words([w for w in parse_words(s.exclude_words) if w != fix.v]))
    elif fix.do == "words_clear":
        await repo.update_search(s.id, include_words="")
    elif fix.do == "price":
        moved = await A.apply_price(s, s.min_price, int(fix.v))
    elif fix.do == "wide":
        d = A.draft_of(s)
        d["region" if site == "drom" else "city"] = None if site == "drom" else av.ALL_RUSSIA
        if W.auto_name({**W.from_json(s.spec), "pmin": s.min_price, "pmax": s.max_price}, s.name):
            d.pop("name", None)
        moved = await A.update_from_draft(s, d)
    elif fix.do == "sound":
        await repo.update_search(s.id, silent=True, loud_good=True)
    await _finish(s, monitor, moved, undo=before)
    return fix


async def undo(s: Search, monitor) -> bool:
    before = stored(s).get("undo")
    if not before or not can_undo(s):
        return False
    fields = {k: v for k, v in before.items() if k in BEFORE}
    moved = fields.get("url") != s.url
    if moved:
        fields.update(initialized=False, next_check_at=A.soon())
    await repo.update_search(s.id, **fields)
    await _finish(s, monitor, moved, undo=None)
    return True


async def _finish(s: Search, monitor, moved: bool, undo: dict | None) -> None:
    fresh = await repo.get_search(s.id)
    if fresh is None:
        return
    await _save(fresh, fixes=[], undo=undo, done=now(), mark=mark(fresh))
    monitor.shelf.forget(s.id)
    if moved:                                             # выдача другая: запоминаем её, чтобы не прислать всё подряд
        monitor._spawn(A.first_check(s.id, A.draft_of(fresh), monitor))


async def for_user(user: User, settings) -> tuple[Search, Advice] | None:
    """Один совет на сегодня: сначала про то, что молчит."""
    searches = await repo.list_searches(user.id)
    if any(now() - stored(s).get("at", 0) < 86400 for s in searches):
        return None
    for s in searches:
        if (advice := await offer(s, user, settings)) is not None:
            return s, advice
    return None
