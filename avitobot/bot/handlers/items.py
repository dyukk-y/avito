"""Карточки объявлений: вопросы продавцу, избранное, скрытие, подробный разбор, разбор по ссылке."""
from __future__ import annotations

import asyncio
import logging
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ... import sites
from ...analysis.price import compute_stats
from ...analysis.questions import build_questions
from ...analysis.text import analyze
from ...avito.parser import BlockedError, Listing
from ...db import repo
from ...db.models import Item, Search, User
from ...monitor.service import Monitor
from ...runtime import Runtime
from ..callbacks import QCB, FavCB, ItemCB
from ..cards import (
    QUICK_TEXT,
    build_composed,
    card_keyboard,
    composed_keyboard,
    composed_text,
    full_text,
    money,
    questions_keyboard,
    questions_text,
    quick_keyboard,
)
from ..keyboards import BTN_FAV, BTN_LINK, MENU_BUTTONS, main_menu
from .searches import add_search

log = logging.getLogger(__name__)
router = Router(name="items")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


async def _load(pk: int, user: User) -> tuple[Item, Search] | None:
    row = await repo.get_item(pk)
    if not row or row[1].user_id != user.id:
        return None
    return row


async def _context(item: Item, search: Search, user: User):
    listing = repo.item_to_listing(item)
    stats = compute_stats(await repo.recent_prices(search.id)) if search.kind == "search" else None
    analysis = analyze(listing, search.url or listing.url, stats.median if stats else None)
    custom = [(t.id, t.text) for t in await repo.list_templates(user.id)]
    prepared, default_mask = build_questions(listing, analysis, custom)
    return listing, analysis, stats, prepared, default_mask


async def _ensure_full(item: Item, monitor: Monitor) -> tuple[Item, str]:
    """Догружает страницу объявления (полное описание, характеристики). Возвращает (item, ошибка)."""
    if item.is_full:
        return item, ""
    try:
        full = await asyncio.wait_for(monitor.load_full(item.url), timeout=60)
    except BlockedError:
        return item, (f"{'Дром' if item.item_id.startswith('d') else 'Авито'} временно ограничил доступ — "
                      "вопросы подобраны по карточке из выдачи")
    except LookupError:
        return item, "Объявление, похоже, снято с публикации"
    except Exception as exc:
        log.info("Не удалось догрузить %s: %s", item.url, exc)
        return item, "Не удалось открыть объявление — вопросы подобраны по карточке из выдачи"
    if full:
        await repo.save_full_item(item.id, full)
        row = await repo.get_item(item.id)
        if row:
            return row[0], ""
    return item, ""


# --------------------------------------------------------------- кнопки карточки

@router.callback_query(ItemCB.filter(F.action == "q"))
async def cb_questions(cb: CallbackQuery, callback_data: ItemCB, user: User, monitor: Monitor) -> None:
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer("Объявление уже удалено из базы", show_alert=True)
        return
    item, search = row
    await cb.answer("⏳ Читаю объявление и подбираю вопросы…" if not item.is_full else "")
    item, warn = await _ensure_full(item, monitor)
    listing, analysis, _, prepared, mask = await _context(item, search, user)
    text = questions_text(listing, analysis, prepared, mask)
    if warn:
        text += f"\n\n<i>ℹ️ {escape(warn)}</i>"
    await cb.message.answer(text, reply_markup=questions_keyboard(item.id, prepared, mask, item.url),
                            link_preview_options=NO_PREVIEW)


@router.callback_query(ItemCB.filter(F.action == "full"))
async def cb_full(cb: CallbackQuery, callback_data: ItemCB, user: User, monitor: Monitor) -> None:
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer("Объявление уже удалено из базы", show_alert=True)
        return
    item, search = row
    await cb.answer("⏳ Открываю объявление…")
    item, warn = await _ensure_full(item, monitor)
    listing, analysis, stats, _, _ = await _context(item, search, user)
    text = full_text(listing, analysis, stats)
    if warn:
        text += f"\n\n<i>ℹ️ {escape(warn)}</i>"
    await cb.message.answer(text, reply_markup=card_keyboard(item.id, item.url, full=True),
                            link_preview_options=NO_PREVIEW)


@router.callback_query(ItemCB.filter(F.action == "fav"))
async def cb_fav(cb: CallbackQuery, callback_data: ItemCB, user: User) -> None:
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer("Объявление уже удалено из базы", show_alert=True)
        return
    item, _ = row
    added = await repo.add_favorite(user.id, item.item_id, item.title, item.url, item.price)
    await cb.answer("⭐ Добавлено в избранное" if added else "Уже в избранном")
    try:
        await cb.message.edit_reply_markup(reply_markup=card_keyboard(item.id, item.url, in_favorites=True,
                                                                      full=(cb.message.text or "").startswith("🔍")))
    except TelegramBadRequest:
        pass


@router.callback_query(ItemCB.filter(F.action == "hide"))
async def cb_hide(cb: CallbackQuery, callback_data: ItemCB, user: User) -> None:
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer()
        return
    await repo.hide_item(user.id, row[0].item_id)
    await cb.answer("🙈 Скрыто — больше не покажу, даже если цена изменится")
    try:
        await cb.message.delete()
    except TelegramBadRequest:
        pass


# --------------------------------------------------------------- конструктор сообщения продавцу

@router.callback_query(QCB.filter())
async def cb_qs(cb: CallbackQuery, callback_data: QCB, user: User) -> None:
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer("Объявление уже удалено из базы", show_alert=True)
        return
    item, search = row
    listing, analysis, _, prepared, _ = await _context(item, search, user)
    mask, st, op = callback_data.mask, callback_data.st, callback_data.op
    full_mask = (1 << len(prepared)) - 1
    mask &= full_mask

    try:
        if op == "t":
            mask ^= 1 << callback_data.i
            await cb.message.edit_text(questions_text(listing, analysis, prepared, mask),
                                       reply_markup=questions_keyboard(item.id, prepared, mask, item.url, st),
                                       link_preview_options=NO_PREVIEW)
            await cb.answer()
        elif op == "edit":
            await cb.message.edit_text(questions_text(listing, analysis, prepared, mask),
                                       reply_markup=questions_keyboard(item.id, prepared, mask, item.url, st),
                                       link_preview_options=NO_PREVIEW)
            await cb.answer()
        elif op == "done":
            if not mask:
                await cb.answer("Отметьте хотя бы один вопрос", show_alert=True)
                return
            style = {"s": "short", "f": "full"}.get(st, user.msg_style)
            st = "s" if style == "short" else "f"
            message = build_composed(prepared, mask, listing, style, user.signature)
            await cb.message.edit_text(composed_text(message),
                                       reply_markup=composed_keyboard(item.id, mask, message, item.url, st),
                                       link_preview_options=NO_PREVIEW)
            await cb.answer()
        elif op == "quick":
            await cb.message.edit_text(QUICK_TEXT, reply_markup=quick_keyboard(item.id, prepared, mask, item.url, st))
            await cb.answer()
        else:
            await cb.answer()
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            log.warning("Не удалось обновить вопросы: %s", exc)
        await cb.answer()


# --------------------------------------------------------------- избранное

@router.message(Command("favorites"))
@router.message(F.text == BTN_FAV)
async def cmd_favorites(message: Message, user: User) -> None:
    favs = await repo.list_favorites(user.id)
    if not favs:
        await message.answer("⭐ Избранное пусто. Нажмите «⭐ В избранное» под любым объявлением.")
        return
    lines = ["⭐ <b>Избранное</b>"]
    kb = InlineKeyboardBuilder()
    for n, f in enumerate(favs, 1):
        lines.append(f"{n}. <a href=\"{escape(f.url)}\">{escape(f.title[:70])}</a> — {money(f.price)}")
        kb.button(text=f"❌ {n}", callback_data=FavCB(action="del", id=f.id))
    kb.adjust(6)
    await message.answer("\n".join(lines), reply_markup=kb.as_markup(), link_preview_options=NO_PREVIEW)


@router.callback_query(FavCB.filter(F.action == "del"))
async def cb_fav_del(cb: CallbackQuery, callback_data: FavCB, user: User) -> None:
    await repo.remove_favorite(user.id, callback_data.id)
    await cb.answer("Удалено из избранного")
    favs = await repo.list_favorites(user.id)
    if not favs:
        await cb.message.edit_text("⭐ Избранное пусто.")
        return
    lines = ["⭐ <b>Избранное</b>"]
    kb = InlineKeyboardBuilder()
    for n, f in enumerate(favs, 1):
        lines.append(f"{n}. <a href=\"{escape(f.url)}\">{escape(f.title[:70])}</a> — {money(f.price)}")
        kb.button(text=f"❌ {n}", callback_data=FavCB(action="del", id=f.id))
    kb.adjust(6)
    await cb.message.edit_text("\n".join(lines), reply_markup=kb.as_markup(), link_preview_options=NO_PREVIEW)


# --------------------------------------------------------------- разбор объявления по ссылке

@router.message(F.text == BTN_LINK)
async def btn_link(message: Message) -> None:
    await message.answer("🔗 Пришлите ссылку на объявление Авито или Дрома — разберу его: что продавец не указал, "
                         "есть ли тревожные признаки, как цена относительно рынка, и подготовлю вопросы продавцу.\n\n"
                         "<i>Можно просто переслать сообщение со ссылкой или «Поделиться» из приложения.</i>")


async def analyze_link(message: Message, user: User, url: str, monitor: Monitor) -> None:
    site = sites.site_of(url) or "avito"
    url = sites.normalize_item(site, url)
    wait = await message.answer("⏳ Открываю объявление и разбираю…")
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
    item = await repo.upsert_link_item(user.id, listing)
    search = await repo.links_search(user.id)
    listing, analysis, stats, prepared, mask = await _context(item, search, user)
    text = full_text(listing, analysis, stats)
    if warn:
        text += f"\n\n<i>ℹ️ {escape(warn)}</i>"
    try:
        await wait.delete()
    except TelegramBadRequest:
        pass
    await message.answer(text, reply_markup=card_keyboard(item.id, item.url, full=True),
                         link_preview_options=NO_PREVIEW)
    await message.answer(questions_text(listing, analysis, prepared, mask),
                         reply_markup=questions_keyboard(item.id, prepared, mask, item.url),
                         link_preview_options=NO_PREVIEW)


@router.message(F.text & ~F.text.in_(MENU_BUTTONS) & ~F.text.startswith("/"))
@router.message(F.caption)
async def any_text(message: Message, user: User, rt: Runtime, monitor: Monitor) -> None:
    """Любой текст: если в нём ссылка Авито/Дрома — понимаем, что с ней делать."""
    text = message.text or message.caption or ""
    url = sites.find_url(text)
    if not url:
        await message.answer("Не понял 🙂 Чтобы следить за объявлениями — «➕ Новое отслеживание».\n"
                             "Или пришлите ссылку с Авито/Дрома: на <b>выдачу</b> — добавлю отслеживание, "
                             "на <b>объявление</b> — разберу его и подготовлю вопросы продавцу.",
                             reply_markup=main_menu())
        return
    _, kind = sites.classify(url)
    if kind == "item":
        await analyze_link(message, user, url, monitor)
    elif kind == "search":
        await add_search(message, user, url, rt)
    else:
        await message.answer("Не понял, что это за ссылка. Пришлите ссылку на выдачу или на объявление.")

