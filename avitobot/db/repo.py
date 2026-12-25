"""Все запросы к базе в одном месте."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, delete, func, select, update

from ..analysis.junk import fingerprint
from ..analysis.market import Sample
from ..avito.parser import Listing, parse_age
from .models import KV, BlockedSeller, Favorite, Hidden, Item, MarketDay, Pending, PricePoint, Search, Template, User
from .session import session

GONE = "уже снято с публикации"
RESERVED = "забронировано другим покупателем"          # освободится — пришлём
RESTORED = "↩️ возвращено"          # пользователь вернул из отсева: фильтры это объявление больше не трогают


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


# --------------------------------------------------------------- пользователи

async def get_or_create_user(user_id: int, username: str | None, full_name: str, allowed: bool) -> User:
    async with session() as s:
        user = await s.get(User, user_id)
        if user is None:
            user = User(id=user_id, username=username, full_name=full_name[:128], is_allowed=allowed)
            s.add(user)
        else:
            user.username = username
            user.full_name = full_name[:128]
            if allowed and not user.is_allowed:
                user.is_allowed = True
            user.is_blocked_bot = False
        await s.commit()
        return user


async def get_user(user_id: int) -> User | None:
    async with session() as s:
        return await s.get(User, user_id)


async def update_user(user_id: int, **fields) -> None:
    async with session() as s:
        await s.execute(update(User).where(User.id == user_id).values(**fields))
        await s.commit()


async def set_user_allowed(user_id: int, allowed: bool) -> bool:
    async with session() as s:
        user = await s.get(User, user_id)
        if user is None:
            user = User(id=user_id, full_name="", is_allowed=allowed)
            s.add(user)
        else:
            user.is_allowed = allowed
        await s.commit()          # отслеживания не трогаем: без доступа они не проверяются, вернут доступ — продолжатся
        return True


async def list_users(limit: int = 50) -> list[tuple[User, int]]:
    async with session() as s:
        cnt = (select(Search.user_id, func.count(Search.id).label("n")).group_by(Search.user_id).subquery())
        rows = await s.execute(
            select(User, func.coalesce(cnt.c.n, 0)).outerjoin(cnt, cnt.c.user_id == User.id)
            .order_by(User.created_at.desc()).limit(limit))
        return [(u, n) for u, n in rows.all()]


async def mark_user_blocked_bot(user_id: int) -> None:
    """Человек заблокировал бота: проверки замирают (см. due_searches) и сами продолжатся, когда он вернётся."""
    await update_user(user_id, is_blocked_bot=True)


# --------------------------------------------------------------- поиски

async def count_searches(user_id: int) -> int:
    async with session() as s:
        return await s.scalar(select(func.count(Search.id))
                              .where(Search.user_id == user_id, Search.kind == "search")) or 0


async def create_search(user_id: int, name: str, url: str, interval: int, site: str = "avito", spec: str = "",
                        **fields) -> Search:
    async with session() as s:
        fields.setdefault("next_check_at", utcnow())
        search = Search(user_id=user_id, name=name, url=url, interval=interval, site=site, spec=spec, **fields)
        s.add(search)
        await s.commit()
        return search


async def get_search(search_id: int, user_id: int | None = None) -> Search | None:
    async with session() as s:
        search = await s.get(Search, search_id)
        if search and user_id is not None and search.user_id != user_id:
            return None
        return search


async def list_searches(user_id: int) -> list[Search]:
    async with session() as s:
        return list(await s.scalars(select(Search).where(Search.user_id == user_id, Search.kind == "search")
                                    .order_by(Search.id)))


async def links_search(user_id: int) -> Search:
    """Служебный «поиск», куда складываются объявления, присланные ссылкой."""
    async with session() as s:
        found = await s.scalar(select(Search).where(Search.user_id == user_id, Search.kind == "links"))
        if found:
            return found
        search = Search(user_id=user_id, name="📎 Присланные ссылки", url="", kind="links", is_active=False,
                        initialized=True)
        s.add(search)
        await s.commit()
        return search


async def update_search(search_id: int, **fields) -> None:
    if fields.get("initialized") is False:       # ссылка изменилась: цены и «лучшее» прежней выдачи больше не считаем
        fields.setdefault("scope_at", utcnow())
    async with session() as s:
        if fields.get("initialized") is False:   # …и график цен начинается заново
            await s.execute(delete(MarketDay).where(MarketDay.search_id == search_id))
        await s.execute(update(Search).where(Search.id == search_id).values(**fields))
        await s.commit()


async def finish_check(search_id: int, url: str, found: int = 0, junk: int = 0, **fields) -> bool:
    """Итог проверки. Если за время проверки пользователь изменил отслеживание — ничего не трогаем:
    новая выдача должна запуститься с чистого листа."""
    async with session() as s:
        res = await s.execute(update(Search).where(Search.id == search_id, Search.url == url)
                              .values(found=Search.found + found, junk_total=func.coalesce(Search.junk_total, 0) + junk,
                                      **fields))
        await s.commit()
        return bool(res.rowcount)


async def delete_search(search_id: int) -> None:
    async with session() as s:
        await s.execute(delete(Pending).where(Pending.item_pk.in_(select(Item.id).where(Item.search_id == search_id))))
        await s.execute(delete(Item).where(Item.search_id == search_id))
        await s.execute(delete(MarketDay).where(MarketDay.search_id == search_id))
        await s.execute(delete(Search).where(Search.id == search_id))
        await s.commit()


async def due_searches(now: datetime, limit: int = 20) -> list[Search]:
    async with session() as s:
        q = (select(Search).join(User, User.id == Search.user_id)
             .where(Search.is_active.is_(True), Search.next_check_at <= now, User.is_blocked_bot.is_(False),
                    User.is_allowed.is_(True))
             .order_by(Search.next_check_at).limit(limit))
        return list(await s.scalars(q))


async def search_stats(user_id: int | None = None) -> dict:
    async with session() as s:
        base = select(func.count(Search.id)).where(Search.kind == "search")
        active = base.where(Search.is_active.is_(True))
        if user_id is not None:
            base = base.where(Search.user_id == user_id)
            active = active.where(Search.user_id == user_id)
        items_q = select(func.count(Item.id))
        if user_id is not None:
            items_q = items_q.join(Search, Search.id == Item.search_id).where(Search.user_id == user_id)
        return {
            "searches": await s.scalar(base) or 0,
            "active": await s.scalar(active) or 0,
            "items": await s.scalar(items_q) or 0,
            "users": await s.scalar(select(func.count(User.id))) or 0,
        }


# --------------------------------------------------------------- объявления

async def known_items(search_id: int, item_ids: list[str]) -> dict[str, Item]:
    if not item_ids:
        return {}
    async with session() as s:
        rows = await s.scalars(select(Item).where(Item.search_id == search_id, Item.item_id.in_(item_ids)))
        return {r.item_id: r for r in rows}


EXTRA = ("views", "views_today", "views_days", "seller_since", "seller_reply")
FULL_FRESH = timedelta(hours=6)       # столько верим прочитанной странице: потом цена и просмотры другие, а то и продано


def _extra(l: Listing) -> str:
    known = {name: v for name in EXTRA if (v := getattr(l, name)) not in (None, "")}
    return json.dumps(known, ensure_ascii=False) if known else ""


def _loads(raw: str | None) -> dict:
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def is_stale(item: Item) -> bool:
    """Страницу читали давно (или в прошлой версии бота, когда время не запоминали)."""
    return item.is_full and (item.full_at is None or utcnow() - item.full_at > FULL_FRESH)


def _item_from_listing(search_id: int, l: Listing, notified: bool, reason: str = "") -> Item:
    return Item(search_id=search_id, fp=fingerprint(l), skip_reason=reason[:80],
                item_id=l.item_id, title=l.title[:255], url=l.url, price=l.price, base_price=l.price,
                seller_id=l.seller_id[:80],
                first_price=l.price, description=l.description, address=l.address[:255],
                date_text=l.date_text[:64], image_url=l.image_url, seller=l.seller[:128],
                seller_type=l.seller_type[:40], seller_rating=l.seller_rating[:40], specs=l.specs[:300], extra=_extra(l),
                params=json.dumps(l.params, ensure_ascii=False) if l.params else "", is_full=l.is_full,
                full_at=utcnow() if l.is_full else None,
                images=json.dumps(l.images) if len(l.images) > 1 else "",
                has_delivery=l.has_delivery, notified=notified, first_seen=utcnow(), last_seen=utcnow())


def _date_now(item: Item) -> str:
    """«5 минут назад» было верно, когда бот увидел объявление. Показываем позже — пересчитываем."""
    text = item.date_text or ""
    passed = utcnow() - item.first_seen if item.first_seen else timedelta(0)
    if passed < timedelta(minutes=10) or not re.search(r"назад|только что", text, re.I):
        return text
    age = parse_age(text)
    if age is None:
        return text
    minutes = int((age + passed).total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} мин. назад"
    return f"{minutes // 60} ч. назад" if minutes < 48 * 60 else f"{minutes // 1440} дн. назад"


def photos_of(item: Item) -> list[str]:
    try:
        found = json.loads(item.images) if item.images else []
    except ValueError:
        found = []
    return [x for x in found if isinstance(x, str)] or ([item.image_url] if item.image_url else [])


def item_to_listing(item: Item) -> Listing:
    extra = {k: v for k, v in _loads(item.extra).items() if k in EXTRA}
    if item.full_at is None or utcnow() - item.full_at > timedelta(hours=12):
        extra.pop("views_today", None)                 # «сегодня» было не сегодня
    return Listing(item_id=item.item_id, title=item.title, url=item.url, price=item.price,
                   description=item.description or "", address=item.address or "", date_text=_date_now(item),
                   image_url=item.image_url, seller=item.seller or "", seller_type=item.seller_type or "",
                   seller_rating=item.seller_rating or "", has_delivery=item.has_delivery, params=_loads(item.params),
                   is_full=item.is_full, images=photos_of(item), specs=item.specs or "", seller_id=item.seller_id or "",
                   site="drom" if item.item_id.startswith("d") else "avito", **extra)


async def save_full_item(item_pk: int, l: Listing) -> None:
    """Обновляет объявление данными со страницы объявления."""
    values = dict(description=l.description, is_full=True, full_at=utcnow(), has_delivery=l.has_delivery,
                  params=json.dumps(l.params, ensure_ascii=False) if l.params else "",
                  seller=l.seller[:128], seller_type=l.seller_type[:40], seller_rating=l.seller_rating[:40])
    if extra := _extra(l):
        values["extra"] = extra
    if l.images:
        values["images"] = json.dumps(l.images)
    if l.seller_id:
        values["seller_id"] = l.seller_id[:80]
    if l.title and l.title != "Без названия":
        values["title"] = l.title[:255]
    if l.price:
        values["price"] = l.price
    if l.address:
        values["address"] = l.address[:255]
    if l.image_url:
        values["image_url"] = l.image_url
    if l.date_text:                 # дату из выдачи не перебиваем: она привязана к моменту, когда бот увидел объявление
        values["date_text"] = case((Item.date_text == "", l.date_text[:64]), else_=Item.date_text)
    if l.specs:
        values["specs"] = l.specs[:300]
    async with session() as s:
        await s.execute(update(Item).where(Item.id == item_pk).values(**values))
        await s.commit()


async def upsert_link_item(user_id: int, l: Listing) -> Item:
    search = await links_search(user_id)
    async with session() as s:
        item = await s.scalar(select(Item).where(Item.search_id == search.id, Item.item_id == l.item_id))
        if item is None:
            item = _item_from_listing(search.id, l, notified=True)
            s.add(item)
            await s.commit()
            return item
    await save_full_item(item.id, l)
    result = await get_item(item.id)
    assert result is not None
    return result[0]


async def add_items(search_id: int, listings: list[Listing], notified: bool,
                    reasons: dict[str, str] | None = None) -> list[Item]:
    if not listings:
        return []
    reasons = reasons or {}
    async with session() as s:
        items = [_item_from_listing(search_id, l, notified, reasons.get(l.item_id, "")) for l in listings]
        s.add_all(items)
        await s.commit()
        return items


async def touch_items(search_id: int, item_ids: list[str]) -> None:
    if not item_ids:
        return
    async with session() as s:
        await s.execute(update(Item).where(Item.search_id == search_id, Item.item_id.in_(item_ids))
                        .values(last_seen=utcnow()))
        await s.commit()


async def update_item_price(item_pk: int, price: int | None, base_price: int | None = None) -> None:
    values: dict = {"price": price, "last_seen": utcnow()}
    if base_price is not None:
        values["base_price"] = base_price
    async with session() as s:
        await s.execute(update(Item).where(Item.id == item_pk).values(**values))
        await s.commit()


async def update_item(item_pk: int, **fields) -> None:
    async with session() as s:
        await s.execute(update(Item).where(Item.id == item_pk).values(**fields))
        await s.commit()


async def get_item(item_pk: int) -> tuple[Item, Search] | None:
    async with session() as s:
        row = (await s.execute(select(Item, Search).join(Search, Search.id == Item.search_id)
                               .where(Item.id == item_pk))).first()
        return (row[0], row[1]) if row else None


async def searches_with(user_id: int, item_id: str) -> list[Search]:
    """Работающие отслеживания, в выдаче которых есть это объявление."""
    async with session() as s:
        return list(await s.scalars(select(Search).join(Item, Item.search_id == Search.id).where(
            Search.user_id == user_id, Search.kind == "search", Search.is_active.is_(True), Item.item_id == item_id)))


async def find_in_searches(user_id: int, item_id: str) -> Search | None:
    """Отслеживание пользователя, в выдаче которого есть это объявление."""
    async with session() as s:
        return await s.scalar(select(Search).join(Item, Item.search_id == Search.id)
                              .where(Search.user_id == user_id, Search.kind == "search", Item.item_id == item_id).limit(1))


def _in_scope(search_id: int):
    """Только объявления нынешней выдачи: после смены ссылки старые остаются в базе, но в расчётах не участвуют."""
    since = select(Search.scope_at).where(Search.id == search_id).scalar_subquery()
    return Item.last_seen >= func.coalesce(since, datetime(2000, 1, 1))


async def market_samples(search_id: int, limit: int = 400) -> list[Sample]:
    """Цены нормальных объявлений поиска — без шлака: чехлы за 500 ₽ не должны занижать цену телефона."""
    async with session() as s:
        rows = await s.execute(
            select(Item.title, Item.price, Item.item_id)
            .where(Item.search_id == search_id, Item.price.is_not(None), Item.skip_reason.not_like("🧹%"), _in_scope(search_id))
            .order_by(Item.last_seen.desc()).limit(limit))
        return [Sample(t, p, i) for t, p, i in rows.all() if p]


async def cleanup_items(days: int) -> int:
    border = utcnow() - timedelta(days=days)
    async with session() as s:
        stale = Item.last_seen < border, Item.item_id.not_in(select(Favorite.item_id))       # избранное не забываем
        await s.execute(delete(Pending).where(Pending.item_pk.in_(select(Item.id).where(*stale))))
        res = await s.execute(delete(Item).where(*stale))
        await s.execute(delete(PricePoint).where(PricePoint.at < utcnow() - timedelta(days=180)))
        await s.commit()
        return res.rowcount or 0


# --------------------------------------------------------------- избранное / скрытые

async def add_favorite(user_id: int, item_id: str, title: str, url: str, price: int | None,
                       image_url: str | None = None, **fields) -> bool:
    async with session() as s:
        exists = await s.scalar(select(Favorite.id).where(Favorite.user_id == user_id, Favorite.item_id == item_id))
        if exists:
            return False
        s.add(Favorite(user_id=user_id, item_id=item_id, title=title[:255], url=url, price=price, first_price=price,
                       checked_at=utcnow(), image_url=image_url, **fields))
        await s.commit()
        return True


async def get_favorite(user_id: int, fav_id: int) -> Favorite | None:
    async with session() as s:
        return await s.scalar(select(Favorite).where(Favorite.user_id == user_id, Favorite.id == fav_id))


async def favorite_by_item(user_id: int, item_id: str) -> Favorite | None:
    async with session() as s:
        return await s.scalar(select(Favorite).where(Favorite.user_id == user_id, Favorite.item_id == item_id))


async def favorites_among(user_id: int, item_ids: list[str]) -> dict[str, Favorite]:
    if not item_ids:
        return {}
    async with session() as s:
        return {f.item_id: f for f in await s.scalars(select(Favorite).where(Favorite.user_id == user_id,
                                                                            Favorite.item_id.in_(item_ids)))}


async def due_reminders(now: datetime, limit: int = 20) -> list[tuple[Favorite, User]]:
    async with session() as s:
        rows = await s.execute(select(Favorite, User).join(User, User.id == Favorite.user_id)
                               .where(Favorite.remind_at.is_not(None), Favorite.remind_at <= now, User.is_allowed.is_(True),
                                      User.is_blocked_bot.is_(False)).order_by(Favorite.remind_at).limit(limit))
        return [(f, u) for f, u in rows.all()]


async def remove_favorite(user_id: int, fav_id: int) -> None:
    async with session() as s:
        await s.execute(delete(Favorite).where(Favorite.user_id == user_id, Favorite.id == fav_id))
        await s.commit()


async def list_favorites(user_id: int) -> list[Favorite]:
    async with session() as s:
        return list(await s.scalars(select(Favorite).where(Favorite.user_id == user_id)
                                    .order_by(Favorite.added_at.desc(), Favorite.id.desc()).limit(100)))


async def due_favorite(older_than: timedelta) -> tuple[Favorite, User] | None:
    """Избранное, которое давно не проверяли (снижение цены, снятие с публикации)."""
    border = utcnow() - older_than
    async with session() as s:
        row = (await s.execute(
            select(Favorite, User).join(User, User.id == Favorite.user_id)
            .where(Favorite.gone.is_not(True), Favorite.stage.not_in(("bought", "no")),
                   (Favorite.checked_at.is_(None)) | (Favorite.checked_at <= border),
                   User.is_allowed.is_(True), User.is_blocked_bot.is_(False))
            .order_by(Favorite.checked_at.is_not(None), Favorite.checked_at).limit(1))).first()
        return (row[0], row[1]) if row else None


async def update_favorite(fav_id: int, **fields) -> None:
    async with session() as s:
        await s.execute(update(Favorite).where(Favorite.id == fav_id).values(**fields))
        await s.commit()


# --------------------------------------------------------------- история цен

async def add_price_point(item_id: str, price: int) -> None:
    """Запоминает новую цену. Два отслеживания увидели одну и ту же перемену — точка всё равно одна."""
    async with session() as s:
        last = await s.scalar(select(PricePoint.price).where(PricePoint.item_id == item_id)
                              .order_by(PricePoint.id.desc()).limit(1))
        if last != price:
            s.add(PricePoint(item_id=item_id, price=price, at=utcnow()))
            await s.commit()


async def price_history(item_id: str, since: datetime | None, first: int | None, now_price: int | None) -> list[tuple[datetime, int]]:
    """Цена по времени: какой увидели впервые, все перемены и нынешняя."""
    async with session() as s:
        rows = (await s.execute(select(PricePoint.at, PricePoint.price).where(PricePoint.item_id == item_id)
                                .order_by(PricePoint.id))).all()
    out = [(since, first)] if since and first else []
    out += [(at, p) for at, p in rows if not since or at >= since]
    if now_price and (not out or out[-1][1] != now_price):
        out.append((utcnow(), now_price))
    return [x for i, x in enumerate(out) if i == 0 or x[1] != out[i - 1][1]]


async def save_market_day(search_id: int, day: str, median: int, low: int, high: int, count: int) -> None:
    async with session() as s:
        await s.merge(MarketDay(search_id=search_id, day=day, median=median, low=low, high=high, count=count))
        await s.commit()


async def market_days(search_id: int, limit: int = 60) -> list[MarketDay]:
    async with session() as s:
        rows = list(await s.scalars(select(MarketDay).where(MarketDay.search_id == search_id)
                                    .order_by(MarketDay.day.desc()).limit(limit)))
        return rows[::-1]


async def prices_since(search_id: int, since: datetime) -> list[int]:
    """Цены нормальных объявлений, которые были в выдаче не раньше since."""
    async with session() as s:
        return [p for p in await s.scalars(
            select(Item.price).where(Item.search_id == search_id, Item.price.is_not(None), Item.last_seen >= since,
                                     Item.skip_reason.not_like("🧹%"), _in_scope(search_id))) if p]


# --------------------------------------------------------------- продавцы, которых не показывать

async def block_seller(user_id: int, seller_id: str, name: str) -> bool:
    async with session() as s:
        exists = await s.scalar(select(BlockedSeller.id).where(BlockedSeller.user_id == user_id,
                                                               BlockedSeller.seller_id == seller_id))
        if exists:
            return False
        s.add(BlockedSeller(user_id=user_id, seller_id=seller_id[:80], name=name[:128]))
        await s.commit()
        return True


async def unblock_seller(user_id: int, pk: int) -> None:
    async with session() as s:
        await s.execute(delete(BlockedSeller).where(BlockedSeller.user_id == user_id, BlockedSeller.id == pk))
        await s.commit()


async def blocked_sellers(user_id: int) -> list[BlockedSeller]:
    async with session() as s:
        return list(await s.scalars(select(BlockedSeller).where(BlockedSeller.user_id == user_id)
                                    .order_by(BlockedSeller.id.desc())))


async def hide_item(user_id: int, item_id: str) -> None:
    async with session() as s:
        exists = await s.scalar(select(Hidden.id).where(Hidden.user_id == user_id, Hidden.item_id == item_id))
        if not exists:
            s.add(Hidden(user_id=user_id, item_id=item_id))
            await s.commit()


async def unhide_item(user_id: int, item_id: str) -> None:
    async with session() as s:
        await s.execute(delete(Hidden).where(Hidden.user_id == user_id, Hidden.item_id == item_id))
        await s.commit()


async def taste_mark(user_id: int) -> tuple[int, int]:
    """Меняется, когда пользователь что-то скрыл или добавил продавца в чёрный список, — тогда ленту пора пересчитать."""
    async with session() as s:
        hidden = await s.scalar(select(func.count(Hidden.id)).where(Hidden.user_id == user_id))
        sellers = await s.scalar(select(func.coalesce(func.sum(BlockedSeller.id), 0)).where(BlockedSeller.user_id == user_id))
        return hidden or 0, sellers or 0


async def hidden_ids(user_id: int, item_ids: list[str]) -> set[str]:
    if not item_ids:
        return set()
    async with session() as s:
        rows = await s.scalars(select(Hidden.item_id).where(Hidden.user_id == user_id, Hidden.item_id.in_(item_ids)))
        return set(rows)


# --------------------------------------------------------------- шаблоны

async def list_templates(user_id: int) -> list[Template]:
    async with session() as s:
        return list(await s.scalars(select(Template).where(Template.user_id == user_id).order_by(Template.id)))


async def add_template(user_id: int, text: str) -> None:
    async with session() as s:
        s.add(Template(user_id=user_id, text=text[:250]))
        await s.commit()


async def delete_template(user_id: int, tpl_id: int) -> None:
    async with session() as s:
        await s.execute(delete(Template).where(Template.user_id == user_id, Template.id == tpl_id))
        await s.commit()


# --------------------------------------------------------------- отложенные уведомления

async def add_pending(user_id: int, item_pk: int, kind: str, old_price: int | None = None) -> None:
    async with session() as s:
        s.add(Pending(user_id=user_id, item_pk=item_pk, kind=kind, old_price=old_price))
        await s.commit()


async def users_with_pending() -> list[int]:
    async with session() as s:
        return list(await s.scalars(select(Pending.user_id).join(User, User.id == Pending.user_id)
                                    .where(User.is_allowed.is_(True), User.is_blocked_bot.is_(False)).distinct()))


async def list_pending(user_id: int) -> list[tuple[Pending, Item, Search]]:
    """Очередь пользователя. Строка удаляется только после доставки — перезапуск бота ничего не теряет."""
    async with session() as s:
        rows = (await s.execute(
            select(Pending, Item, Search).join(Item, Item.id == Pending.item_pk)
            .join(Search, Search.id == Item.search_id)
            .where(Pending.user_id == user_id).order_by(Pending.id))).all()
        return [(p, i, se) for p, i, se in rows]


async def delete_pending(ids: list[int]) -> None:
    async with session() as s:
        await s.execute(delete(Pending).where(Pending.id.in_(ids)))
        await s.commit()


# --------------------------------------------------------------- настройки бота (key-value)

async def kv_all() -> dict[str, str]:
    async with session() as s:
        return {row.key: row.value for row in await s.scalars(select(KV))}


async def kv_set(key: str, value: str) -> None:
    async with session() as s:
        row = await s.get(KV, key)
        if row is None:
            s.add(KV(key=key, value=value))
        else:
            row.value = value
        await s.commit()


# --------------------------------------------------------------- аналитика поиска

async def search_items(search_id: int, limit: int = 10, order: str = "new") -> list[Item]:
    async with session() as s:
        q = select(Item).where(Item.search_id == search_id)
        if order == "cheap":
            q = q.where(Item.price.is_not(None), Item.last_seen >= utcnow() - timedelta(days=2),
                        Item.skip_reason.not_like("🧹%"), _in_scope(search_id)).order_by(Item.price)
        else:
            q = q.order_by(Item.first_seen.desc(), Item.id.desc())
        return list(await s.scalars(q.limit(limit)))


async def has_items(search_id: int) -> bool:
    """Видел ли бот хоть одно объявление нынешней выдачи."""
    async with session() as s:
        return await s.scalar(select(Item.id).where(Item.search_id == search_id, _in_scope(search_id)).limit(1)) is not None


async def current_items(search_id: int, hours: float = 26, limit: int = 150, with_junk: bool = False) -> list[Item]:
    """Что сейчас в выдаче — для «🏆 Лучшее сейчас» и для подсчёта «сколько прошло бы через фильтры»."""
    async with session() as s:
        last = await s.scalar(select(func.max(Item.last_seen)).where(Item.search_id == search_id))
        if last is None:
            return []
        q = (select(Item).where(Item.search_id == search_id, Item.last_seen >= last - timedelta(hours=hours),
                                Item.skip_reason != GONE, _in_scope(search_id),
                                *(() if with_junk else (Item.skip_reason.not_like("🧹%"),)))
             .order_by(Item.last_seen.desc(), Item.id.desc()).limit(limit))
        return list(await s.scalars(q))


async def items_since(search_id: int, since: datetime, notified: bool = True) -> list[Item]:
    async with session() as s:
        return list(await s.scalars(select(Item).where(Item.search_id == search_id, Item.first_seen >= since,
                                                       Item.notified.is_(notified)).order_by(Item.id.desc())))


async def items_seen(search_id: int, since: datetime) -> list[Item]:
    """Всё, что появилось с этого времени, — и присланное, и отсеянное."""
    async with session() as s:
        return list(await s.scalars(select(Item).where(Item.search_id == search_id, Item.first_seen >= since, _in_scope(search_id))
                                    .order_by(Item.id.desc())))


async def users_awake() -> list[User]:
    """Люди с доступом, у которых есть работающие отслеживания."""
    async with session() as s:
        return list(await s.scalars(select(User).where(User.is_allowed.is_(True), User.is_blocked_bot.is_(False), User.id.in_(
            select(Search.user_id).where(Search.is_active.is_(True), Search.kind == "search")))))


async def recent_items(search_id: int, limit: int = 400) -> list[Item]:
    """Объявления отслеживания для ленты: свежие — первыми."""
    async with session() as s:
        return list(await s.scalars(select(Item).where(Item.search_id == search_id, _in_scope(search_id))
                                    .order_by(Item.first_seen.desc(), Item.id.desc()).limit(limit)))


async def items_by_ids(user_id: int, item_ids: list[str]) -> dict[str, tuple[Item, Search]]:
    """Объявления пользователя по номерам площадки; из нескольких отслеживаний — то, где данных больше."""
    if not item_ids:
        return {}
    async with session() as s:
        rows = await s.execute(select(Item, Search).join(Search, Search.id == Item.search_id)
                               .where(Search.user_id == user_id, Item.item_id.in_(item_ids))
                               .order_by(Item.is_full, Search.kind == "search", Item.last_seen))
        return {i.item_id: (i, se) for i, se in rows.all()}


async def users_for_digest(hour: int, today: str) -> list[User]:
    async with session() as s:
        return list(await s.scalars(select(User).where(User.digest_hour == hour, User.is_allowed.is_(True),
                                                       User.is_blocked_bot.is_(False), User.digest_last != today)))


async def new_per_day(search_id: int, days: int = 7) -> list[int]:
    """Сколько новых объявлений появлялось по дням (последние N дней, по возрастанию даты)."""
    start = utcnow().replace(hour=0, minute=0, second=0) - timedelta(days=days - 1)
    async with session() as s:
        rows = await s.scalars(select(Item.first_seen).where(Item.search_id == search_id, Item.first_seen >= start,
                                                             Item.notified.is_(True)))
        counts = [0] * days
        for dt in rows:
            idx = (dt.date() - start.date()).days
            if 0 <= idx < days:
                counts[idx] += 1
        return counts


# --------------------------------------------------------------- фильтр шлака

async def fp_seen(search_id: int, fps: list[str]) -> dict[str, list[tuple[str, str]]]:
    """Какие отпечатки уже встречались в этом поиске: отпечаток → (продавец, описание) каждого такого объявления.

    Проданные и забронированные до того, как бот их прислал, не в счёт: человек их так и не видел."""
    fps = [f for f in set(fps) if f]
    out: dict[str, list[tuple[str, str]]] = {}
    if not fps:
        return out
    async with session() as s:
        rows = await s.execute(select(Item.fp, Item.seller_id, Item.description).where(
            Item.search_id == search_id, Item.fp.in_(fps), Item.notified.is_(True) | Item.skip_reason.not_in([GONE, RESERVED])))
        for fp, seller, text in rows:
            out.setdefault(fp, []).append((seller or "", text or ""))
    return out


async def notified_elsewhere(user_id: int, item_ids: list[str], search_id: int) -> set[str]:
    """Объявления, которые уже присылались пользователю из других его отслеживаний."""
    if not item_ids:
        return set()
    async with session() as s:
        rows = await s.scalars(
            select(Item.item_id).join(Search, Search.id == Item.search_id)
            .where(Search.user_id == user_id, Search.id != search_id, Item.notified.is_(True),
                   Item.item_id.in_(item_ids)))
        return set(rows)


async def skipped_items(search_id: int, limit: int = 20, offset: int = 0) -> list[Item]:
    async with session() as s:
        return list(await s.scalars(select(Item).where(Item.search_id == search_id, Item.skip_reason.not_in(("", RESTORED)))
                                    .order_by(Item.first_seen.desc(), Item.id.desc()).offset(offset).limit(limit)))


async def skipped_total(search_id: int) -> int:
    async with session() as s:
        return await s.scalar(select(func.count(Item.id)).where(Item.search_id == search_id, Item.skip_reason.not_in(("", RESTORED)))) or 0


async def skipped_counts(search_id: int, days: int = 7) -> dict[str, int]:
    border = utcnow() - timedelta(days=days)
    async with session() as s:
        rows = await s.execute(select(Item.skip_reason, func.count(Item.id))
                               .where(Item.search_id == search_id, Item.skip_reason.not_in(("", RESTORED)), Item.first_seen >= border)
                               .group_by(Item.skip_reason))
        return dict(sorted(((r, n) for r, n in rows.all()), key=lambda x: -x[1]))


async def set_site_active(user_id: int, site: str, active: bool) -> int:
    async with session() as s:
        q = update(Search).where(Search.user_id == user_id, Search.kind == "search", Search.site == site)
        values: dict = {"is_active": active}
        if active:
            values.update(next_check_at=utcnow(), error_streak=0)
        res = await s.execute(q.values(**values))
        await s.commit()
        return res.rowcount or 0
