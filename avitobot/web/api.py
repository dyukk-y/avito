"""API приложения. Каждый запрос приходит от проверенного пользователя (см. server.py) и видит только его данные."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram.types import BufferedInputFile
from aiohttp import web

from .. import actions as A
from .. import advice, advisor, geo, sites
from .. import prefs as P
from ..analysis import junk as J
from ..analysis.bargain import bargain
from ..analysis.cars import DRIVE, FUEL, GEARBOX
from ..analysis.checklist import CAR_CHECKS, find_vin, kind_of, steps_for
from ..analysis.facts import seller_facts, views_text
from ..analysis.price import compute_stats
from ..analysis.questions import compose_message
from ..analysis.scam import inspect
from ..analysis.text import missing_info
from ..avito import urls as av
from ..avito.parser import BlockedError
from ..avito.state import whole
from ..bot import wizard_logic as W
from ..bot.cards import title_words
from ..bot.handlers.home import IDEAS
from ..db import repo
from ..db.models import Favorite, Item, Search, User
from ..deals import ACTIVE, REMINDERS, STAGES, remind_at
from ..drom import models as dm
from ..drom import urls as dr
from ..monitor.judge import JUNK_MARK, Judge
from ..monitor.service import Monitor
from ..runtime import Runtime
from ..shelf import Card
from . import forms as F

log = logging.getLogger(__name__)
routes = web.RouteTableDef()
PAGE = 30
HEAVY_PER_MINUTE = 12          # сколько раз в минуту один человек может просить бота открыть страницу сайта


class Fail(Exception):
    def __init__(self, status: int, text: str, code: str = "") -> None:
        super().__init__(text)
        self.status, self.text, self.code = status, text, code


@dataclass
class Ctx:
    monitor: Monitor
    rt: Runtime
    busy: dict[int, asyncio.Lock] = field(default_factory=dict)
    used: dict[int, deque] = field(default_factory=dict)

    @asynccontextmanager
    async def heavy(self, uid: int):
        """Обращение к Авито или Дрому: по одному на человека и не слишком часто — иначе сайт ограничит доступ всем."""
        lock = self.busy.setdefault(uid, asyncio.Lock())
        used = self.used.setdefault(uid, deque())
        now = time.monotonic()
        while used and now - used[0] > 60:
            used.popleft()
        if len(used) >= HEAVY_PER_MINUTE:
            raise Fail(429, "Слишком часто. Подождите минуту — иначе сайт примет бота за робота")
        if lock.locked():
            raise Fail(429, "Ещё выполняю прошлый запрос. Подождите пару секунд")
        used.append(now)
        async with lock:
            yield


CTX: web.AppKey[Ctx] = web.AppKey("ctx", Ctx)
USER = web.RequestKey("user", User) if hasattr(web, "RequestKey") else "user"      # ключи появились в aiohttp 3.14


def _ctx(r: web.Request) -> Ctx:
    return r.app[CTX]


def _user(r: web.Request) -> User:
    return r[USER]


def ok(data=None) -> web.Response:
    return web.json_response({} if data is None else data, dumps=lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":")))


async def body(r: web.Request) -> dict:
    try:
        data = await r.json()
    except (ValueError, UnicodeDecodeError):
        raise F.Bad("Не понял запрос") from None
    if not isinstance(data, dict):
        raise F.Bad("Не понял запрос")
    return _whole(data)


def _whole(v):
    """Поле обрезало текст посреди смайлика — и осталась половинка, которую не записать ни в базу, ни в ответ."""
    if isinstance(v, str):
        return whole(v)
    if isinstance(v, list):
        return [_whole(x) for x in v]
    if isinstance(v, dict):
        return {_whole(k): _whole(x) for k, x in v.items()}
    return v


def ts(dt: datetime | None) -> int | None:
    return int(dt.replace(tzinfo=timezone.utc).timestamp()) if dt else None


def _pk(r: web.Request) -> int:
    return min(int(r.match_info["id"]), 2**62)


async def _search(r: web.Request) -> Search:
    s = await repo.get_search(_pk(r), _user(r).id)
    if s is None or s.kind != "search":
        raise Fail(404, "Отслеживание не найдено — возможно, его удалили")
    return s


async def _item(r: web.Request) -> tuple[Item, Search]:
    row = await repo.get_item(_pk(r))
    if row is None or row[1].user_id != _user(r).id:
        raise Fail(404, "Объявление уже удалено из базы")
    return row


def plain(name: str) -> str:
    """«iphone 13 · до 50 тыс · Москва» → через запятые: в заголовке так читается лучше."""
    return name.replace(" · ", ", ")


def _reason(text: str) -> str:
    return text.removeprefix(JUNK_MARK).strip()


# ------------------------------------------------------------------ запуск

@routes.get("/api/boot")
async def boot(r: web.Request) -> web.Response:
    user, ctx = _user(r), _ctx(r)
    return ok({"user": {"name": user.full_name, "admin": ctx.rt.is_admin(user.id)}, "settings": await settings_json(user, ctx),
               "searches": await searches_json(user, ctx), "deals": len([f for f in await repo.list_favorites(user.id)
                                                                          if f.stage in ACTIVE and not f.gone]),
               "limits": {"searches": ctx.rt.max_searches, "interval": ctx.rt.min_interval}, "dict": DICT})


def _dict() -> dict:
    def rules(site: str, auto: bool) -> list[dict]:
        return [{"key": x.key, "label": x.label, "hint": x.hint} for x in J.rules_for(site, auto)]
    pairs = lambda table: [{"key": k, "label": v[0]} for k, v in table.items()]  # noqa: E731
    return {
        "categories": [{"key": slug, "label": re.sub(r"^[^\w«]+", "", name)} for name, slug in av.CATEGORIES],
        "auto_cats": sorted(P.AUTO_CATS),
        "cities": {"avito": [{"key": av.ALL_RUSSIA, "label": "Вся Россия"}] + [{"key": k, "label": n} for n, k in av.POPULAR_CITIES],
                   "drom": [{"key": 0, "label": "Вся Россия"}] + [{"key": k, "label": n} for n, k in dr.REGIONS]},
        "brands": [{"key": k, "label": n} for n, k in [*dr.BRANDS, *dr.MORE_BRANDS]],
        "gearbox": pairs(GEARBOX), "fuel": pairs(FUEL), "drive": pairs(DRIVE),
        "stop": [{"key": k, "label": v[0].removeprefix("🚫 "), "rule": W.PRESET_RULE[k]} for k, v in W.STOP_PRESETS.items()],
        "levels": [{"key": k, "label": J.LEVEL_TITLES[k]} for k in J.LEVELS],
        "presets": {site: {lv: sorted(J.preset(site, lv)) for lv in J.LEVELS} for site in P.SITES},
        "rules": {"avito": rules("avito", False), "avito_auto": rules("avito", True), "drom": rules("drom", True)},
        "intervals": W.INTERVALS, "ages": P.MAX_AGES, "drops": P.DROPS,
        "stages": [{"key": k, "icon": v[0], "label": v[1], "active": k in ACTIVE} for k, v in STAGES.items()],
        "reminders": [{"key": k, "label": v} for k, v in REMINDERS.items()],
        "ideas": IDEAS,
    }


DICT = _dict()


# ------------------------------------------------------------------ лента

def card_json(c: Card, favs: dict[str, Favorite] | set[str] = frozenset()) -> dict:
    return {"pk": c.pk, "search": c.search_id, "site": c.site, "title": c.title, "url": c.url, "price": c.price,
            "first": c.first_price, "drop": c.drop, "img": c.image, "place": c.address, "specs": c.specs, "seller": c.seller_type,
            "seen": ts(c.first_seen), "new": c.new, "reason": _reason(c.reason), "score": c.score, "diff": c.diff,
            "median": c.median, "risk": c.risk, "fav": c.item_id in favs}


TABS = {
    "all": lambda c: c.ok,
    "deals": lambda c: c.ok and not c.risk and c.diff is not None and c.diff <= -10,
    "dropped": lambda c: c.ok and c.drop >= 3,
    "skipped": lambda c: not c.ok,
}
ORDERS = {
    "new": lambda c: (-c.first_seen.timestamp(), c.pk),
    "score": lambda c: (-c.score, -c.first_seen.timestamp()),
    "cheap": lambda c: (c.price or 10**15, -c.score),
    "diff": lambda c: (c.diff if c.diff is not None else 999, -c.score),
}


@routes.get("/api/feed")
async def feed(r: web.Request) -> web.Response:
    user, ctx, q = _user(r), _ctx(r), r.query
    tab, order = F.choice(q.get("tab", "all"), TABS), F.choice(q.get("sort", "new"), ORDERS)
    offset = int(q["offset"]) if q.get("offset", "").isdigit() else 0
    searches = [s for s in await repo.list_searches(user.id) if s.kind == "search"]
    if q.get("search", "").isdigit():
        searches = [s for s in searches if s.id == int(q["search"])]
    cards = await ctx.monitor.shelf.all_cards(user, searches)
    words = [w for w in F.text(q.get("q", ""), 80).lower().replace("ё", "е").split() if w]
    if words:
        cards = [c for c in cards if all(w in f"{c.title} {c.specs} {c.address}".lower().replace("ё", "е") for w in words)]
    day = repo.utcnow() - timedelta(hours=24)
    rows = sorted((c for c in cards if TABS[tab](c)), key=ORDERS[order])
    page = rows[offset:offset + PAGE]
    fresh = [c for c in cards if c.ok and c.new and c.first_seen >= day]
    best = max((c for c in fresh if c.score >= 65 and not c.risk and c.price), key=lambda c: (c.score, c.first_seen), default=None)
    favs = await repo.favorites_among(user.id, [c.item_id for c in page] + ([best.item_id] if best else []))
    return ok({"items": [card_json(c, favs) for c in page], "total": len(rows), "more": len(rows) > offset + PAGE,
               "best": card_json(best, favs) if best and not words and not offset else None,
               "fresh": len(fresh), "skipped_day": sum(1 for c in cards if not c.ok and c.first_seen >= day),
               "counts": {k: sum(1 for c in cards if f(c)) for k, f in TABS.items()}})


# ------------------------------------------------------------------ объявление

@routes.get("/api/items/{id:\\d+}")
async def item_view(r: web.Request) -> web.Response:
    return ok(await item_json(*await _item(r), _user(r), _ctx(r)))


async def item_json(item: Item, search: Search, user: User, ctx: Ctx, warn: str = "") -> dict:
    listing, a, prepared, mask = await A.question_set(item, search, user)
    judge = await A.judge_for(item, search, user, ctx.rt.settings)
    v = judge.recheck(item) if search.kind == "search" else judge.look(listing)
    m, s = v.market, v.score
    b = bargain(listing, m, A.days_seen(item), item.first_price, user.signature)
    fav = await repo.favorite_by_item(user.id, item.item_id)
    diff = round((listing.price - m.stats.median) / m.stats.median * 100) if m and listing.price else None
    return {
        "pk": item.id, "site": listing.site, "title": listing.title, "url": listing.url, "price": listing.price,
        "first": item.first_price, "img": listing.image_url, "photos": listing.images, "place": listing.address, "date": listing.date_text,
        "specs": listing.specs, "text": listing.description, "params": listing.params, "delivery": listing.has_delivery,
        "seller": {"name": listing.seller, "type": listing.seller_type, "rating": listing.seller_rating, "known": bool(item.seller_id),
                   "about": seller_facts(listing)},
        "views": views_text(listing), "stale": repo.is_stale(item) and item.skip_reason != repo.GONE,
        "seen": ts(item.first_seen), "last": ts(item.last_seen), "full": item.is_full, "warn": warn, "reason": _reason(v.reason),
        "rule": J.RULES[v.rule].label if v.rule else "", "gone": item.skip_reason == repo.GONE,
        "reserved": v.reason == repo.RESERVED,
        "search": {"id": search.id, "name": plain(search.name)} if search.kind == "search" else None,
        "history": [[ts(at), p] for at, p in await repo.price_history(item.item_id, item.first_seen, item.first_price, item.price)],
        "market": {"median": m.stats.median, "low": m.stats.low, "high": m.stats.high, "count": m.stats.count, "similar": m.similar,
                   "diff": diff} if m else None,
        "score": {"value": s.value, "label": s.label.split(" ", 1)[1], "plus": s.plus, "minus": s.minus} if s else None,
        "flags": a.flags, "condition": a.condition, "missing": missing_info(a),
        "questions": [{"key": p.key, "label": p.label, "text": p.text, "on": bool(mask >> i & 1)} for i, p in enumerate(prepared)],
        "style": user.msg_style,
        "bargain": {"offer": b.offer, "aim": b.aim, "percent": b.percent, "chance": b.chance, "reasons": b.reasons,
                    "message": b.message} if b else None,
        "fav": fav_json(fav, item.id) if fav else None, "words": title_words(listing) if search.kind == "search" else [],
    }


@routes.post("/api/items/{id:\\d+}/open")
async def item_open(r: web.Request) -> web.Response:
    """Открывает объявление на сайте: полное описание, характеристики, продавец."""
    user, ctx = _user(r), _ctx(r)
    item, search = await _item(r)
    warn = ""
    if not item.is_full or repo.is_stale(item):
        async with ctx.heavy(user.id):
            item, warn = await A.ensure_full(item, ctx.monitor, refresh=True)
        ctx.monitor.shelf.forget(search.id)
    return ok(await item_json(item, search, user, ctx, warn))


@routes.post("/api/items/{id:\\d+}/message")
async def item_message(r: web.Request) -> web.Response:
    user, data = _user(r), await body(r)
    item, search = await _item(r)
    listing, _, prepared, _ = await A.question_set(item, search, user)
    keys = set(F.picked(data.get("keys"), {p.key for p in prepared}))
    style = F.choice(data.get("style", user.msg_style), ("full", "short"))
    return ok({"text": compose_message([p for p in prepared if p.key in keys], listing, style, user.signature)})


@routes.post("/api/items/{id:\\d+}/fav")
async def item_fav(r: web.Request) -> web.Response:
    user, on = _user(r), F.flag((await body(r)).get("on"))
    item, _ = await _item(r)
    if on:
        await repo.add_favorite(user.id, item.item_id, item.title, item.url, item.price, item.image_url)
    fav = await repo.favorite_by_item(user.id, item.item_id)
    if fav and not on:
        await repo.remove_favorite(user.id, fav.id)
        fav = None
    return ok({"fav": fav_json(fav, item.id) if fav else None})


@routes.post("/api/items/{id:\\d+}/dislike")
async def item_dislike(r: web.Request) -> web.Response:
    """«Не то»: скрыть, продавец, дорого, лишнее слово — фильтры подстраиваются сами."""
    user, data = _user(r), await body(r)
    item, search = await _item(r)
    what = F.choice(data.get("what"), ("hide", "seller", "price", "word"))
    note = "Скрыто"
    if what == "seller":
        if not item.seller_id:
            raise Fail(409, "Продавец пока неизвестен: сначала откройте полное описание")
        await repo.block_seller(user.id, item.seller_id, item.seller or "без имени")
        note = "Объявления этого продавца больше не придут"
    elif what in ("price", "word"):
        if search.kind != "search":
            raise Fail(409, "Это объявление прислано ссылкой — у него нет отслеживания")
        if what == "price":
            if not item.price:
                raise Fail(409, "У объявления нет цены")
            await A.only_cheaper(search, item.price)
            note = f"В «{plain(search.name)}» теперь только дешевле"
        else:
            word = F.choice(data.get("word"), title_words(repo.item_to_listing(item)), "Слово")
            await A.add_stop_word(search, word)
            note = f"Слово «{word}» теперь в стоп-словах"
    await repo.hide_item(user.id, item.item_id)
    return ok({"note": note})


@routes.post("/api/items/{id:\\d+}/restore")
async def item_restore(r: web.Request) -> web.Response:
    user, ctx, (item, search) = _user(r), _ctx(r), await _item(r)
    rule = (await A.judge_for(item, search, user, ctx.rt.settings)).recheck(item).rule
    await repo.unhide_item(user.id, item.item_id)
    await repo.update_item(item.id, skip_reason=repo.RESTORED, notified=True)
    ctx.monitor.shelf.forget(search.id)
    return ok({"rule": {"key": rule, "label": J.RULES[rule].label} if rule else None})


@routes.post("/api/link")
async def link(r: web.Request) -> web.Response:
    """Любая ссылка: объявление — разбираем, выдача — готовим отслеживание."""
    user, ctx = _user(r), _ctx(r)
    url = sites.find_url(F.text((await body(r)).get("url"), 2000, "Ссылка"))
    site, kind = sites.classify(url) if url else (None, None)
    if not url or not site or not kind:
        raise F.Bad("Пришлите ссылку на объявление или выдачу Авито либо Дрома")
    if kind == "search":
        d = A.apply_profile({"manual_url": sites.normalize_search(site, url), "stop": []}, user, ctx.rt, site)
        return ok({"draft": public_draft(d)})
    async with ctx.heavy(user.id):
        item, _, _ = await A.open_link(user, url, ctx.monitor)
    return ok({"item": item.id})


# ------------------------------------------------------------------ сделки

def fav_json(f: Favorite, pk: int | None = None, img: str | None = None) -> dict:
    return {"id": f.id, "pk": pk, "title": f.title, "url": f.url, "price": f.price, "first": f.first_price,
            "img": f.image_url or img, "site": "drom" if f.item_id.startswith("d") else "avito", "stage": f.stage or "watch",
            "note": f.note or "", "target": f.target_price, "remind": ts(f.remind_at), "gone": f.gone, "reserved": bool(f.reserved),
            "added": ts(f.added_at),
            "checked": ts(f.checked_at), "looked": A.looked_keys(f)}


@routes.get("/api/deals")
async def deals(r: web.Request) -> web.Response:
    user = _user(r)
    favs = await repo.list_favorites(user.id)
    rows = await repo.items_by_ids(user.id, [f.item_id for f in favs])
    return ok({"items": [fav_json(f, rows[f.item_id][0].id if f.item_id in rows else None,
                                  rows[f.item_id][0].image_url if f.item_id in rows else None) for f in favs]})


async def _fav(r: web.Request) -> Favorite:
    f = await repo.get_favorite(_user(r).id, _pk(r))
    if f is None:
        raise Fail(404, "Этого объявления уже нет в избранном")
    return f


async def deal_json(f: Favorite, user: User) -> dict:
    """Сделка целиком: с чек-листом под этот товар, а для машины — с бесплатными базами."""
    listing, category, row = await A.deal_context(user, f)
    auto = kind_of(listing, category) == "auto"
    return {**fav_json(f, row[0].id if row else None, row[0].image_url if row else None),
            "steps": [{"key": s.key, "text": s.text, "how": s.how} for s in steps_for(listing, category)],
            "checks": [{"label": label, "url": url} for label, url in CAR_CHECKS] if auto else [], "vin": find_vin(listing) if auto else ""}


@routes.get("/api/deals/{id:\\d+}")
async def deal_view(r: web.Request) -> web.Response:
    return ok(await deal_json(await _fav(r), _user(r)))


@routes.post("/api/scam")
async def scam(r: web.Request) -> web.Response:
    """🛡 Похоже ли сообщение продавца на обман."""
    text = (await body(r)).get("text")
    if not isinstance(text, str) or not text.strip():
        raise F.Bad("Вставьте сообщение продавца или ссылку")
    rep = inspect(text[:4000])
    return ok({"level": rep.level, "title": rep.title, "advice": rep.advice, "found": [{"what": w, "tip": t} for w, t in rep.found]})


@routes.patch("/api/deals/{id:\\d+}")
async def deal_edit(r: web.Request) -> web.Response:
    f, data, fields = await _fav(r), await body(r), {}
    user = _user(r)
    if "stage" in data:
        fields["stage"] = F.choice(data["stage"], STAGES, "Этап")
        if fields["stage"] not in ACTIVE:
            fields.update(remind_at=None, target_price=None)
    if "note" in data:
        if not isinstance(data["note"], str):
            raise F.Bad("Заметка: нужен текст")
        fields["note"] = data["note"].replace("\x00", "").strip()[:500]
    if "target" in data:
        target = F.number(data["target"], 1, F.MAX_PRICE, "Цена") if data["target"] else None
        if target and f.price and target >= f.price:
            raise F.Bad("Цена уже ниже. Укажите сумму, до которой стоит подождать")
        fields["target_price"] = target
    if "looked" in data:
        listing, category, _ = await A.deal_context(user, f)
        fields["looked"] = ",".join(F.picked(data["looked"], {s.key for s in steps_for(listing, category)}))
    if "remind" in data:
        when = data["remind"]
        fields["remind_at"] = None if when is None else remind_at(
            F.choice(when, REMINDERS, "Напоминание"), datetime.now(_ctx(r).rt.settings.tz)).astimezone(timezone.utc).replace(tzinfo=None)
    if fields:
        await repo.update_favorite(f.id, **fields)
    fresh = await repo.get_favorite(user.id, f.id) or f
    out = await deal_json(fresh, user)
    if fields.get("stage") == "bought" and f.stage != "bought":
        p = await A.purchase(user, fresh, _ctx(r).rt.settings)
        out["bought"] = {"saved": p.saved, "versus": p.versus, "searches": [{"id": s.id, "name": plain(s.name)} for s in p.searches[:5]]}
    return ok(out)


@routes.delete("/api/deals/{id:\\d+}")
async def deal_delete(r: web.Request) -> web.Response:
    f = await _fav(r)
    await repo.remove_favorite(_user(r).id, f.id)
    return ok()


# ------------------------------------------------------------------ отслеживания

def public_draft(d: dict) -> dict:
    """Черновик для приложения: без служебных полей, слова — только те, что вписал человек."""
    d = {**d}
    if d.get("fallback_model"):
        d.setdefault("model_name", d["fallback_model"])
        W.drop_fallback(d)
    out = {k: v for k, v in d.items() if not k.startswith("_") and k not in {"edit_id", "msg_id", "step", "model", "name"}}
    out["auto_name"] = W.default_name({k: v for k, v in d.items() if k != "name"})
    out["name"] = d.get("name", "") if d.get("name") != out["auto_name"] else ""
    out["auto_name"] = plain(out["auto_name"])
    if d.get("site") == "drom":
        out["place"] = "Вся Россия" if not d.get("region") else dr.REGION_BY_CODE.get(d["region"], f"регион {d['region']}")
    else:
        out["place"] = av.city_title(d.get("city") or av.ALL_RUSSIA)
    return out


def search_draft(s: Search) -> dict:
    d = A.draft_of(s)
    if not W.auto_name({**W.from_json(s.spec), "pmin": s.min_price, "pmax": s.max_price}, s.name):
        d["name"] = s.name
    return d


async def searches_json(user: User, ctx: Ctx) -> list[dict]:
    return [await search_json(s, user, ctx) for s in await repo.list_searches(user.id) if s.kind == "search"]


async def search_json(s: Search, user: User, ctx: Ctx) -> dict:
    cards = await ctx.monitor.shelf.cards(s, user)
    now = [c for c in cards if s.last_ok_at and c.last_seen >= s.last_ok_at - timedelta(minutes=2)]
    day = repo.utcnow() - timedelta(hours=24)
    days = await repo.market_days(s.id, 14)
    return {
        "id": s.id, "name": plain(s.name), "site": s.site or "avito", "url": s.url, "active": s.is_active, "silent": s.silent,
        "loud_good": s.loud_good,
        "interval": s.interval, "checked": ts(s.last_check_at), "ok_at": ts(s.last_ok_at), "ready": s.initialized,
        "checking": ctx.monitor.is_checking(s.id),
        "error": s.last_error if s.error_streak or "ограничил доступ" in s.last_error else "", "count": len(now),
        "passed": sum(1 for c in now if c.ok), "fresh": sum(1 for c in cards if c.ok and c.new and c.first_seen >= day),
        "median": days[-1].median if days else None, "trend": [d.median for d in days],
        "about": W.price_label(s.min_price, s.max_price) if s.min_price or s.max_price else "", "tip": advice.current(s) is not None,
    }


@routes.get("/api/searches")
async def searches(r: web.Request) -> web.Response:
    return ok({"items": await searches_json(_user(r), _ctx(r))})


@routes.get("/api/searches/{id:\\d+}")
async def search_view(r: web.Request) -> web.Response:
    return ok(await search_full(await _search(r), _user(r), _ctx(r)))


async def search_full(s: Search, user: User, ctx: Ctx) -> dict:
    cards = await ctx.monitor.shelf.cards(s, user)
    now = [c for c in cards if s.last_ok_at and c.last_seen >= s.last_ok_at - timedelta(minutes=2)]
    prices = sorted(c.price for c in cards if c.price and not c.reason.startswith(JUNK_MARK)
                    and c.last_seen >= (s.last_ok_at or repo.utcnow()) - timedelta(hours=26))
    stats = compute_stats(prices, 5)
    reasons: dict[str, int] = {}
    for c in now:
        if not c.ok:
            reasons[_reason(c.reason)] = reasons.get(_reason(c.reason), 0) + 1
    top = sorted((c for c in now if c.ok), key=ORDERS["score"])[:5]
    favs = await repo.favorites_among(user.id, [c.item_id for c in top])
    return {**await search_json(s, user, ctx), "draft": public_draft(search_draft(s)), "junk_total": s.junk_total or 0,
            "checks": s.checks, "rules": sorted(P.search_rules(s, user, ctx.rt.settings)),
            "days": [[d.day, d.median, d.low, d.high, d.count] for d in await repo.market_days(s.id, 60)],
            "prices": prices, "stats": _stats(stats), "new_days": await repo.new_per_day(s.id, 14),
            "reasons": sorted(reasons.items(), key=lambda x: -x[1]), "top": [card_json(c, favs) for c in top],
            "advice": advice_json(s)}


def advice_json(s: Search) -> dict | None:
    a = advice.current(s)
    return {"title": a.title, "text": a.text, "fixes": [{"label": f.label, "effect": f.effect} for f in a.fixes]} if a else None


def _stats(s) -> dict | None:
    return {"median": s.median, "low": s.low, "high": s.high, "count": s.count} if s else None


@routes.post("/api/searches")
async def search_create(r: web.Request) -> web.Response:
    user, ctx, data = _user(r), _ctx(r), await body(r)
    d = F.clean_draft(data.get("draft"), ctx.rt.min_interval)
    d["_both"] = data.get("both") is True
    try:
        made = await A.create_searches(user, d, ctx.rt)
    except A.LimitError:
        raise Fail(409, f"Можно вести не больше {ctx.rt.max_searches} отслеживаний. Удалите ненужное") from None
    return ok({"items": [await search_json(s, user, ctx) for s, _ in made]})


@routes.post("/api/searches/{id:\\d+}/check")
async def search_check(r: web.Request) -> web.Response:
    """Проверить сейчас. Для нового отслеживания это первая проверка: выдача запоминается без уведомлений."""
    s, user, ctx = await _search(r), _user(r), _ctx(r)
    async with ctx.heavy(user.id):
        res = await (ctx.monitor.check_now(s.id, wait=60) if s.initialized else A.first_check(s.id, A.draft_of(s), ctx.monitor))
    fresh = await repo.get_search(s.id, user.id)
    if fresh is None:
        raise Fail(404, "Отслеживание не найдено — возможно, его удалили")
    return ok({**await search_full(fresh, user, ctx),
               "result": {"ok": res.ok, "error": res.error, "total": res.total, "new": res.new, "sent": res.sent, "notes": res.notes}})


@routes.patch("/api/searches/{id:\\d+}")
async def search_edit(r: web.Request) -> web.Response:
    s, user, ctx, data = await _search(r), _user(r), _ctx(r), await body(r)
    changed = False
    if "active" in data:
        await A.set_running(s, F.flag(data["active"]))
    if "silent" in data:
        await repo.update_search(s.id, silent=F.flag(data["silent"]))
    if "rule_off" in data:                                   # «это правило здесь ошибается»
        rule = F.choice(data["rule_off"], J.RULES, "Правило")
        rules = P.search_rules(s, user, ctx.rt.settings) - {rule}
        await repo.update_search(s.id, junk=P.dump_rules(rules, s.site or "avito"))
    if "draft" in data:
        changed = await A.update_from_draft(s, F.clean_draft(data["draft"], ctx.rt.min_interval, A.draft_of(s)))
    fresh = await repo.get_search(s.id, user.id)
    return ok({**await search_full(fresh or s, user, ctx), "changed": changed})


@routes.post("/api/searches/{id:\\d+}/advice")
async def search_advice(r: web.Request) -> web.Response:
    """💡 Принять поправку (номер), вернуть как было, отложить или больше не советовать."""
    s, user, ctx, do = await _search(r), _user(r), _ctx(r), (await body(r)).get("do")
    if isinstance(do, int) and not isinstance(do, bool):
        done = await advisor.apply(s, do, user, ctx.monitor) is not None
    elif do == "undo":
        done = await advisor.undo(s, ctx.monitor)
    elif do in ("later", "never"):
        await advisor.dismiss(s, forever=do == "never")
        done = True
    else:
        raise F.Bad("Не понял, что сделать с советом")
    if not done:
        raise Fail(409, "Фильтры с тех пор поменялись, совет устарел. Обновите экран")
    return ok(await search_full(await repo.get_search(s.id, user.id) or s, user, ctx))


@routes.delete("/api/searches/{id:\\d+}")
async def search_delete(r: web.Request) -> web.Response:
    s = await _search(r)
    await repo.delete_search(s.id)
    _ctx(r).monitor.shelf.forget(s.id)
    return ok()


@routes.post("/api/searches/{id:\\d+}/preview")
async def search_preview(r: web.Request) -> web.Response:
    """Сколько объявлений нынешней выдачи прошло бы с такими фильтрами. Сайт не открываем — ответ мгновенный."""
    s, user, ctx = await _search(r), _user(r), _ctx(r)
    d = F.clean_draft((await body(r)).get("draft"), ctx.rt.min_interval, A.draft_of(s))
    trial = Search(id=s.id, user_id=user.id, site=d["site"], kind="search", **A.draft_fields(d))
    items = await repo.current_items(s.id, hours=0.005, with_junk=True)
    judge = await Judge.build(trial, user, ctx.rt.settings, [i.item_id for i in items])
    verdicts = await asyncio.to_thread(lambda: [judge.recheck(i) for i in items])
    reasons: dict[str, int] = {}
    for v in verdicts:
        if not v.ok:
            reasons[_reason(v.reason)] = reasons.get(_reason(v.reason), 0) + 1
    return ok({"total": len(items), "passed": sum(1 for v in verdicts if v.ok), "changed": trial.url != s.url,
               "reasons": sorted(reasons.items(), key=lambda x: -x[1]), "draft": public_draft(d)})


@routes.post("/api/searches/{id:\\d+}/export")
async def search_export(r: web.Request) -> web.Response:
    """Таблица уходит файлом в чат: скачать её из окна приложения Telegram не даёт."""
    s, user, ctx = await _search(r), _user(r), _ctx(r)
    data = await A.export_csv(s, user, ctx.monitor)
    try:
        await ctx.monitor.bot.send_document(user.id, BufferedInputFile(data, A.csv_name(s)), caption=f"📄 {escape(s.name)}")
    except Exception as exc:
        log.info("Таблица не ушла в чат: %s", exc)
        raise Fail(502, "Не получилось отправить файл в чат. Попробуйте ещё раз") from None
    return ok()


# ------------------------------------------------------------------ новое отслеживание и цены

@routes.post("/api/parse")
async def parse(r: web.Request) -> web.Response:
    """«камри от 2018 до 2 млн новосиб» → заполненная форма."""
    user, ctx = _user(r), _ctx(r)
    d = A.draft_from_text(F.text((await body(r)).get("text"), 100), user, ctx.rt)
    if d is None:
        raise F.Bad("Не понял, что искать. Напишите название товара, например «iphone 13 до 50к»")
    from ..bot import quick
    return ok({"draft": public_draft(d), "car": quick.is_car_draft(d), "understood": sorted(set(d["_signals"]))})


@routes.post("/api/draft")
async def draft(r: web.Request) -> web.Response:
    """Пустая форма площадки с личными настройками; site меняют — машину переносим на другую площадку."""
    from ..bot import quick
    user, ctx, data = _user(r), _ctx(r), await body(r)
    site = F.choice(data.get("site", "avito"), P.SITES, "Площадка")
    raw = data.get("draft")
    if isinstance(raw, dict) and raw.get("site") != site:
        try:
            d = F.clean_draft(raw, ctx.rt.min_interval)
        except F.Bad:
            d = {}
        if d and not d.get("manual_url"):
            if site == "drom":
                return ok({"draft": public_draft(quick.to_drom(d))} if quick.is_car_draft(d) else {"draft": _blank(site, user, ctx)})
            return ok({"draft": public_draft(quick.to_avito(d))})
    return ok({"draft": _blank(site, user, ctx)})


def _blank(site: str, user: User, ctx: Ctx) -> dict:
    return public_draft(A.apply_profile({"stop": []}, user, ctx.rt, site))


@routes.post("/api/estimate")
async def estimate(r: web.Request) -> web.Response:
    """💹 Что продают прямо сейчас по этой форме: цены, отсев, лучшее."""
    user, ctx = _user(r), _ctx(r)
    d = F.clean_draft((await body(r)).get("draft"), ctx.rt.min_interval)
    async with ctx.heavy(user.id):
        try:
            e = await asyncio.wait_for(A.estimate(d, user, ctx.monitor), timeout=90)
        except BlockedError:
            raise Fail(503, f"{sites.NAMES[d['site']]} сейчас ограничил доступ. Попробуйте через несколько минут") from None
        except LookupError:
            raise Fail(404, "Такой страницы на сайте нет. Проверьте город или модель") from None
        except (asyncio.TimeoutError, OSError, RuntimeError) as exc:
            log.info("Оценка не удалась: %s", exc)
            raise Fail(503, "Не удалось открыть сайт. Попробуйте ещё раз чуть позже") from None
    best = [{"title": l.title, "url": l.url, "price": l.price, "img": l.image_url, "place": l.address, "site": l.site,
             "score": v.score.value if v.score else 0,
             "diff": round((l.price - v.market.stats.median) / v.market.stats.median * 100)
             if v.market and v.market.similar and l.price else None} for l, v in e.best]
    return ok({"name": plain(e.name), "url": e.url, "total": e.total, "passed": e.passed, "empty": e.empty, "stats": _stats(e.stats),
               "reasons": [[_reason(k), n] for k, n in e.reasons.items()], "prices": e.prices, "best": best,
               "buy": int(e.stats.median * 0.88) if e.stats else None})


@routes.get("/api/models")
async def models(r: web.Request) -> web.Response:
    brand = F.choice(r.query.get("brand", ""), dr.BRAND_BY_SLUG, "Марка")
    return ok({"items": [name for name, _ in dm.popular(brand, 60)]})


@routes.get("/api/places")
async def places(r: web.Request) -> web.Response:
    """Город по первым буквам или в любой форме: «нск», «в казани»."""
    site, q = F.choice(r.query.get("site", "avito"), P.SITES), F.text(r.query.get("q", ""), 60)
    low = q.lower().replace("ё", "е")
    if len(low) < 2:
        return ok({"items": []})
    titles = [c.title] if (c := geo.find_city(q)) else []
    titles += sorted(t for t in geo.titles() if t.lower().replace("ё", "е").startswith(low))
    found: dict = {}
    for t in titles:
        city = geo.make(t)
        key = city.region if site == "drom" else city.slug
        if key is not None:
            found.setdefault(key, t if site == "avito" or not key else dr.REGION_BY_CODE.get(key, t) + (
                f" ({t})" if dr.REGION_BY_CODE.get(key, t) != t else ""))
    if site == "avito" and not found and (slug := av.city_slug(q)) and F.SLUG.fullmatch(slug):
        found[slug] = q[:1].upper() + q[1:]
    return ok({"items": [{"key": k, "label": v} for k, v in list(found.items())[:8]]})


# ------------------------------------------------------------------ настройки

async def settings_json(user: User, ctx: Ctx) -> dict:
    def site(name: str) -> dict:
        p = P.site_prefs(user, name, ctx.rt.settings)
        place = None
        if p["city"] is not None:
            place = (dr.REGION_BY_CODE.get(int(p["city"]), "Вся Россия") if name == "drom" else av.city_title(p["city"]))
        return {**p, "level": J.level_of(name, set(p["junk"])), "place": place}
    return {"quiet": [user.quiet_from, user.quiet_to] if user.quiet_from is not None else None, "digest": user.digest_hour,
            "signature": user.signature, "style": user.msg_style, "photos": user.show_photos,
            "sites": {name: site(name) for name in P.SITES}, "timezone": ctx.rt.settings.TIMEZONE,
            "templates": [{"id": t.id, "text": t.text} for t in await repo.list_templates(user.id)],
            "sellers": [{"id": b.id, "name": b.name or "без имени"} for b in await repo.blocked_sellers(user.id)]}


async def _settings(r: web.Request) -> web.Response:
    user = await repo.get_user(_user(r).id)
    assert user is not None
    return ok(await settings_json(user, _ctx(r)))


@routes.patch("/api/settings")
async def settings_edit(r: web.Request) -> web.Response:
    user, data, fields = _user(r), await body(r), {}
    if "quiet" in data:
        q = data["quiet"]
        if q is None:
            fields.update(quiet_from=None, quiet_to=None)
        elif isinstance(q, list) and len(q) == 2:
            a, b = (F.number(x, 0, 23, "Час") for x in q)
            if a is None or b is None or a == b:
                raise F.Bad("Тихие часы: начало и конец должны отличаться")
            fields.update(quiet_from=a, quiet_to=b)
        else:
            raise F.Bad("Не понял тихие часы")
    if "digest" in data:
        fields.update(digest_hour=F.number(data["digest"], 0, 23, "Час"), digest_last="")
    if "signature" in data:
        fields["signature"] = F.text(data["signature"], 40, "Подпись")
    if "style" in data:
        fields["msg_style"] = F.choice(data["style"], ("full", "short"), "Стиль")
    if "photos" in data:
        fields["show_photos"] = F.flag(data["photos"])
    if fields:
        await repo.update_user(user.id, **fields)
    return await _settings(r)


@routes.patch("/api/settings/{site:avito|drom}")
async def site_edit(r: web.Request) -> web.Response:
    user, site, data = _user(r), r.match_info["site"], await body(r)
    new: dict = {}
    if "junk" in data:
        v = data["junk"]
        new["junk"] = P.pack_rules(site, set(F.picked(v, J.RULES))) if isinstance(v, list) else F.choice(v, J.LEVELS, "Фильтр шлака")
    if "city" in data:
        v = data["city"]
        if v is not None and site == "drom" and v != 0:
            F.choice(v, dr.REGION_BY_CODE, "Регион")
        if v is not None and site == "avito" and not (isinstance(v, str) and F.SLUG.fullmatch(v)):
            raise F.Bad("Не понял город")
        new["city"] = v
    if "interval" in data:
        new["interval"] = max(_ctx(r).rt.min_interval, F.number(data["interval"], 60, 86400, "Интервал") or 300)
    if "max_age" in data:
        new["max_age"] = F.choice(data["max_age"], P.MAX_AGES, "Свежесть")
    if "drop" in data:
        new["drop"] = F.choice(data["drop"], P.DROPS, "Снижение цены")
    for key in ("silent", "loud_good", "deep"):
        if key in data:
            new[key] = F.flag(data[key])
    if "stop" in data:
        new["stop"] = F.words(data["stop"])
    for key, value in new.items():
        user.site_prefs = P.with_pref(user, site, key, value)
    if new:
        await repo.update_user(user.id, site_prefs=user.site_prefs)
    return await _settings(r)


@routes.post("/api/templates")
async def template_add(r: web.Request) -> web.Response:
    user, text = _user(r), F.text((await body(r)).get("text"), 200, "Вопрос")
    if len(text) < 3:
        raise F.Bad("Слишком коротко — напишите вопрос целиком")
    if len(await repo.list_templates(user.id)) >= 8:
        raise Fail(409, "Своих вопросов может быть не больше восьми")
    await repo.add_template(user.id, text)
    return await _settings(r)


@routes.delete("/api/templates/{id:\\d+}")
async def template_delete(r: web.Request) -> web.Response:
    await repo.delete_template(_user(r).id, _pk(r))
    return await _settings(r)


@routes.delete("/api/sellers/{id:\\d+}")
async def seller_delete(r: web.Request) -> web.Response:
    await repo.unblock_seller(_user(r).id, _pk(r))
    return await _settings(r)
