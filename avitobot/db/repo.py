"""Все запросы к базе в одном месте."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, update

from ..analysis.junk import fingerprint
from ..avito.parser import Listing
from .models import KV, Favorite, Hidden, Item, Pending, Search, Template, User
from .session import session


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
        if not allowed:
            await s.execute(update(Search).where(Search.user_id == user_id).values(is_active=False))
        await s.commit()
        return True


async def list_users(limit: int = 50) -> list[tuple[User, int]]:
    async with session() as s:
        cnt = (select(Search.user_id, func.count(Search.id).label("n")).group_by(Search.user_id).subquery())
        rows = await s.execute(
            select(User, func.coalesce(cnt.c.n, 0)).outerjoin(cnt, cnt.c.user_id == User.id)
            .order_by(User.created_at.desc()).limit(limit))
        return [(u, n) for u, n in rows.all()]


async def mark_user_blocked_bot(user_id: int) -> None:
    async with session() as s:
        await s.execute(update(User).where(User.id == user_id).values(is_blocked_bot=True))
        await s.execute(update(Search).where(Search.user_id == user_id).values(is_active=False))
        await s.commit()


# --------------------------------------------------------------- поиски

async def count_searches(user_id: int) -> int:
    async with session() as s:
        return await s.scalar(select(func.count(Search.id))
                              .where(Search.user_id == user_id, Search.kind == "search")) or 0


async def create_search(user_id: int, name: str, url: str, interval: int, site: str = "avito", spec: str = "",
                        **fields) -> Search:
    async with session() as s:
        search = Search(user_id=user_id, name=name, url=url, interval=interval, next_check_at=utcnow(), site=site,
                        spec=spec, **fields)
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
    async with session() as s:
        await s.execute(update(Search).where(Search.id == search_id).values(**fields))
        await s.commit()


async def delete_search(search_id: int) -> None:
    async with session() as s:
        await s.execute(delete(Pending).where(Pending.item_pk.in_(select(Item.id).where(Item.search_id == search_id))))
        await s.execute(delete(Item).where(Item.search_id == search_id))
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


def _item_from_listing(search_id: int, l: Listing, notified: bool, reason: str = "") -> Item:
    return Item(search_id=search_id, fp=fingerprint(l), skip_reason=reason[:80],
                item_id=l.item_id, title=l.title[:255], url=l.url, price=l.price,
                first_price=l.price, description=l.description, address=l.address[:255],
                date_text=l.date_text[:64], image_url=l.image_url, seller=l.seller[:128],
                seller_type=l.seller_type[:40], seller_rating=l.seller_rating[:20], specs=l.specs[:300],
                params=json.dumps(l.params, ensure_ascii=False) if l.params else "", is_full=l.is_full,
                has_delivery=l.has_delivery, notified=notified, first_seen=utcnow(), last_seen=utcnow())


def item_to_listing(item: Item) -> Listing:
    try:
        params = json.loads(item.params) if item.params else {}
    except ValueError:
        params = {}
    return Listing(item_id=item.item_id, title=item.title, url=item.url, price=item.price,
                   description=item.description or "", address=item.address or "", date_text=item.date_text or "",
                   image_url=item.image_url, seller=item.seller or "", seller_type=item.seller_type or "",
                   seller_rating=item.seller_rating or "", has_delivery=item.has_delivery, params=params,
                   is_full=item.is_full, specs=item.specs or "",
                   site="drom" if item.item_id.startswith("d") else "avito")


async def save_full_item(item_pk: int, l: Listing) -> None:
    """Обновляет объявление данными со страницы объявления."""
    values = dict(description=l.description, is_full=True, has_delivery=l.has_delivery,
                  params=json.dumps(l.params, ensure_ascii=False) if l.params else "",
                  seller=l.seller[:128], seller_type=l.seller_type[:40], seller_rating=l.seller_rating[:20])
    if l.title and l.title != "Без названия":
        values["title"] = l.title[:255]
    if l.price:
        values["price"] = l.price
    if l.address:
        values["address"] = l.address[:255]
    if l.image_url:
        values["image_url"] = l.image_url
    if l.date_text:
        values["date_text"] = l.date_text[:64]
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


async def update_item_price(item_pk: int, price: int | None) -> None:
    async with session() as s:
        await s.execute(update(Item).where(Item.id == item_pk).values(price=price, last_seen=utcnow()))
        await s.commit()


async def get_item(item_pk: int) -> tuple[Item, Search] | None:
    async with session() as s:
        row = (await s.execute(select(Item, Search).join(Search, Search.id == Item.search_id)
                               .where(Item.id == item_pk))).first()
        return (row[0], row[1]) if row else None


async def recent_prices(search_id: int, limit: int = 300) -> list[int]:
    async with session() as s:
        rows = await s.scalars(select(Item.price).where(Item.search_id == search_id, Item.price.is_not(None))
                               .order_by(Item.last_seen.desc()).limit(limit))
        return [p for p in rows if p]


async def cleanup_items(days: int) -> int:
    border = utcnow() - timedelta(days=days)
    async with session() as s:
        old = select(Item.id).where(Item.last_seen < border)
        await s.execute(delete(Pending).where(Pending.item_pk.in_(old)))
        res = await s.execute(delete(Item).where(Item.last_seen < border))
        await s.commit()
        return res.rowcount or 0


# --------------------------------------------------------------- избранное / скрытые

async def add_favorite(user_id: int, item_id: str, title: str, url: str, price: int | None) -> bool:
    async with session() as s:
        exists = await s.scalar(select(Favorite.id).where(Favorite.user_id == user_id, Favorite.item_id == item_id))
        if exists:
            return False
        s.add(Favorite(user_id=user_id, item_id=item_id, title=title[:255], url=url, price=price))
        await s.commit()
        return True


async def remove_favorite(user_id: int, fav_id: int) -> None:
    async with session() as s:
        await s.execute(delete(Favorite).where(Favorite.user_id == user_id, Favorite.id == fav_id))
        await s.commit()


async def list_favorites(user_id: int) -> list[Favorite]:
    async with session() as s:
        return list(await s.scalars(select(Favorite).where(Favorite.user_id == user_id)
                                    .order_by(Favorite.added_at.desc()).limit(50)))


async def hide_item(user_id: int, item_id: str) -> None:
    async with session() as s:
        exists = await s.scalar(select(Hidden.id).where(Hidden.user_id == user_id, Hidden.item_id == item_id))
        if not exists:
            s.add(Hidden(user_id=user_id, item_id=item_id))
            await s.commit()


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
        return list(await s.scalars(select(Pending.user_id).distinct()))


async def pop_pending(user_id: int) -> list[tuple[Pending, Item, Search]]:
    async with session() as s:
        rows = (await s.execute(
            select(Pending, Item, Search).join(Item, Item.id == Pending.item_pk)
            .join(Search, Search.id == Item.search_id)
            .where(Pending.user_id == user_id).order_by(Pending.id))).all()
        await s.execute(delete(Pending).where(Pending.user_id == user_id))
        await s.commit()
        return [(p, i, se) for p, i, se in rows]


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
            q = q.where(Item.price.is_not(None), Item.last_seen >= utcnow() - timedelta(days=2)).order_by(Item.price)
        else:
            q = q.order_by(Item.first_seen.desc(), Item.id.desc())
        return list(await s.scalars(q.limit(limit)))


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

async def fp_seen(search_id: int, fps: list[str]) -> set[str]:
    """Какие отпечатки уже встречались в этом поиске (у других объявлений)."""
    fps = [f for f in set(fps) if f]
    if not fps:
        return set()
    async with session() as s:
        rows = await s.scalars(select(Item.fp).where(Item.search_id == search_id, Item.fp.in_(fps)))
        return set(rows)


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


async def skipped_items(search_id: int, limit: int = 20) -> list[Item]:
    async with session() as s:
        return list(await s.scalars(select(Item).where(Item.search_id == search_id, Item.skip_reason != "")
                                    .order_by(Item.first_seen.desc(), Item.id.desc()).limit(limit)))


async def skipped_counts(search_id: int, days: int = 7) -> dict[str, int]:
    border = utcnow() - timedelta(days=days)
    async with session() as s:
        rows = await s.execute(select(Item.skip_reason, func.count(Item.id))
                               .where(Item.search_id == search_id, Item.skip_reason != "", Item.first_seen >= border)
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
