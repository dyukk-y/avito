"""Карточки объявлений: вопросы продавцу, избранное, скрытие, подробный разбор, разбор по ссылке."""
from __future__ import annotations

import asyncio
import logging
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ... import sites
from ...analysis import junk as J
from ...analysis.questions import build_questions
from ...analysis.text import analyze
from ...avito.parser import BlockedError, Listing
from ...config import Settings
from ...db import repo
from ...db.models import Item, Search, User
from ...monitor.filters import parse_words
from ...monitor.judge import JUNK_MARK, Judge
from ...monitor.service import Monitor
from ...runtime import Runtime
from ..callbacks import FB, QCB, FavCB, ItemCB, JunkCB, SearchCB, SellerCB
from ..cards import (
    QUICK_TEXT,
    build_composed,
    card_keyboard,
    composed_keyboard,
    composed_text,
    feedback_keyboard,
    full_text,
    money,
    questions_keyboard,
    questions_text,
    quick_keyboard,
    title_words,
    words_keyboard,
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
    analysis = analyze(listing, search.url or listing.url)
    custom = [(t.id, t.text) for t in await repo.list_templates(user.id)]
    prepared, default_mask = build_questions(listing, analysis, custom)
    return listing, analysis, prepared, default_mask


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
    listing, analysis, prepared, mask = await _context(item, search, user)
    text = questions_text(listing, analysis, prepared, mask)
    if warn:
        text += f"\n\n<i>ℹ️ {escape(warn)}</i>"
    await cb.message.answer(text, reply_markup=questions_keyboard(item.id, prepared, mask, item.url),
                            link_preview_options=NO_PREVIEW)


@router.callback_query(ItemCB.filter(F.action == "full"))
async def cb_full(cb: CallbackQuery, callback_data: ItemCB, user: User, monitor: Monitor, settings: Settings) -> None:
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer("Объявление уже удалено из базы", show_alert=True)
        return
    item, search = row
    await cb.answer("⏳ Открываю объявление…")
    item, warn = await _ensure_full(item, monitor)
    listing = repo.item_to_listing(item)
    v = (await Judge.build(search, user, settings)).look(listing)
    text = full_text(listing, v.analysis, v.market, v.score, first_price=item.first_price)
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


async def _markup(cb: CallbackQuery, kb: InlineKeyboardMarkup) -> None:
    try:
        await cb.message.edit_reply_markup(reply_markup=kb)
    except TelegramBadRequest:
        pass


async def _hide(cb: CallbackQuery, user: User, item: Item) -> None:
    await repo.hide_item(user.id, item.item_id)
    try:
        await cb.message.delete()
    except TelegramBadRequest:
        pass


@router.callback_query(ItemCB.filter(F.action == "hide"))          # кнопка на карточках прошлых версий
async def cb_hide(cb: CallbackQuery, callback_data: ItemCB, user: User) -> None:
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer()
        return
    await cb.answer("🙈 Скрыто — больше не покажу, даже если цена изменится")
    await _hide(cb, user, row[0])


@router.callback_query(FB.filter())
async def cb_feedback(cb: CallbackQuery, callback_data: FB, user: User, monitor: Monitor, settings: Settings) -> None:
    """«👎 Не то» → причина → фильтры подстраиваются сами."""
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer("Объявление уже удалено из базы", show_alert=True)
        return
    item, search = row
    listing = repo.item_to_listing(item)
    a = callback_data.a
    regular = search.kind == "search"
    is_full = (cb.message.text or "").startswith("🔍")
    if a == "menu":
        await _markup(cb, feedback_keyboard(item.id, listing))
        await cb.answer("Что не так? Подстрою фильтры")
    elif a == "back":
        await _markup(cb, card_keyboard(item.id, item.url, full=is_full))
        await cb.answer()
    elif a == "words":
        words = title_words(listing)
        if not words or not regular:
            await cb.answer("Для этого объявления стоп-слово не добавить", show_alert=True)
            return
        await _markup(cb, words_keyboard(item.id, words))
        await cb.answer("Какое слово лишнее?")
    elif a == "hide":
        await cb.answer("🙈 Скрыто — больше не покажу, даже если цена изменится")
        await _hide(cb, user, item)
    elif a == "seller":
        if not item.seller_id:
            await cb.answer("Продавец неизвестен — откройте «🔍 Подробнее» и попробуйте снова", show_alert=True)
            return
        await repo.block_seller(user.id, item.seller_id, item.seller or "без имени")
        await cb.answer("🚷 Объявления этого продавца больше не придут")
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(text="🚷 Чёрный список продавцов", callback_data=SellerCB(a="list").pack()))
        await cb.message.answer(f"🚷 Продавец «{escape(item.seller or 'без имени')}» в чёрном списке — его объявления не "
                                "придут ни из одного отслеживания.", reply_markup=kb.as_markup())
        await _hide(cb, user, item)
    elif a == "price":
        if not item.price or not regular:
            await cb.answer("Для этого объявления цену не поменять", show_alert=True)
            return
        limit = max(1, item.price - 1)
        await repo.update_search(search.id, max_price=limit)      # фильтр бота; саму выдачу не перезапускаем
        await cb.answer(f"💰 Теперь только дешевле {money(item.price)}")
        await _tuned(cb, search.id, f"💰 «{escape(search.name)}»: присылаю только дешевле {money(item.price)}.")
        await _hide(cb, user, item)
    elif a == "word":
        words = title_words(listing)
        if callback_data.v >= len(words) or not regular:
            await cb.answer()
            return
        word = words[callback_data.v]
        current = parse_words(search.exclude_words)
        new = f'"{word}"' if len(word) <= 4 else word
        if new not in current:
            await repo.update_search(search.id, exclude_words=", ".join([*current, new])[:500])
        await cb.answer(f"🚫 «{word}» — в стоп-словах")
        await _tuned(cb, search.id, f"🚫 «{escape(search.name)}»: объявления со словом «{escape(word)}» больше не придут.")
        await _hide(cb, user, item)
    elif a == "restore":
        await cb.answer("↩️ Возвращаю")
        rule = J.RULE_BY_REASON.get(item.skip_reason.removeprefix(JUNK_MARK).strip(), "")
        reason = item.skip_reason
        await repo.update_item(item.id, skip_reason="", notified=True)
        v = (await Judge.build(search, user, settings)).look(listing)
        await monitor.send_card(user, item, listing, search, v.market, score=v.score)
        kb = InlineKeyboardBuilder()
        if rule:
            kb.row(InlineKeyboardButton(text=f"Выключить правило «{J.RULES[rule].label}»",
                                        callback_data=JunkCB(sc=f"s{search.id}", a="off", k=rule).pack()))
        kb.row(InlineKeyboardButton(text="🗑 К списку отсеянного",
                                    callback_data=SearchCB(action="skipped", id=search.id).pack()))
        await cb.message.answer(f"↩️ Вернул. Отсеяно было так: <i>{escape(reason) or '—'}</i>."
                                + ("\nЕсли правило часто ошибается именно здесь — выключите его для этого отслеживания:"
                                   if rule else ""), reply_markup=kb.as_markup())
    else:
        await cb.answer()


async def _tuned(cb: CallbackQuery, search_id: int, text: str) -> None:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🎛 Все фильтры", callback_data=SearchCB(action="filters", id=search_id).pack()))
    await cb.message.answer(f"✅ {text}\n<i>Передумаете — поменяйте в фильтрах отслеживания.</i>", reply_markup=kb.as_markup())


# --------------------------------------------------------------- конструктор сообщения продавцу

@router.callback_query(QCB.filter())
async def cb_qs(cb: CallbackQuery, callback_data: QCB, user: User) -> None:
    row = await _load(callback_data.pk, user)
    if not row:
        await cb.answer("Объявление уже удалено из базы", show_alert=True)
        return
    item, search = row
    listing, analysis, prepared, _ = await _context(item, search, user)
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

async def _favorites_view(user: User) -> tuple[str, InlineKeyboardMarkup | None]:
    favs = await repo.list_favorites(user.id)
    if not favs:
        return ("⭐ <b>Избранное пусто</b>\nНажмите «⭐ В избранное» под любым объявлением — я буду следить за ним и сообщу, "
                "если цена снизится или его снимут с публикации."), None
    lines = ["⭐ <b>Избранное</b>\n<i>Слежу за каждым: сообщу о снижении цены и снятии с публикации.</i>\n"]
    kb = InlineKeyboardBuilder()
    for n, f in enumerate(favs[:40], 1):
        price = money(f.price)
        if f.first_price and f.price and f.price != f.first_price:
            diff = round((f.price - f.first_price) / f.first_price * 100)
            price += f" ({'📉 ' if diff < 0 else '📈 +'}{diff}%)"
        lines.append(f"{n}. {'⛔ ' if f.gone else ''}<a href=\"{escape(f.url)}\">{escape(f.title[:60])}</a> — {price}"
                     + (" · <i>снято</i>" if f.gone else ""))
        kb.button(text=f"❌ {n}", callback_data=FavCB(action="del", id=f.id))
    kb.adjust(6)
    if any(f.gone for f in favs):
        kb.row(InlineKeyboardButton(text="🧹 Убрать снятые", callback_data=FavCB(action="clean", id=0).pack()))
    return "\n".join(lines), kb.as_markup()


@router.message(Command("favorites"))
@router.message(F.text == BTN_FAV)
async def cmd_favorites(message: Message, user: User) -> None:
    text, kb = await _favorites_view(user)
    await message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


@router.callback_query(FavCB.filter(F.action.in_({"del", "clean"})))
async def cb_fav_del(cb: CallbackQuery, callback_data: FavCB, user: User) -> None:
    if callback_data.action == "clean":
        for f in await repo.list_favorites(user.id):
            if f.gone:
                await repo.remove_favorite(user.id, f.id)
    else:
        await repo.remove_favorite(user.id, callback_data.id)
    await cb.answer("Удалено из избранного")
    text, kb = await _favorites_view(user)
    try:
        await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass


# --------------------------------------------------------------- разбор объявления по ссылке

@router.message(F.text == BTN_LINK)
async def btn_link(message: Message) -> None:
    await message.answer("🔗 Пришлите ссылку на объявление Авито или Дрома — разберу его: что продавец не указал, "
                         "есть ли тревожные признаки, как цена относительно рынка, и подготовлю вопросы продавцу.\n\n"
                         "<i>Можно просто переслать сообщение со ссылкой или «Поделиться» из приложения.</i>")


async def analyze_link(message: Message, user: User, url: str, monitor: Monitor, settings: Settings) -> None:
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
    listing, analysis, prepared, mask = await _context(item, search, user)
    # Если это объявление есть в одном из отслеживаний — там известны и цены похожих
    source = await repo.find_in_searches(user.id, listing.item_id)
    v = (await Judge.build(source or search, user, settings)).look(listing)
    text = full_text(listing, analysis, v.market, v.score)
    if listing.closed:
        text += "\n\n⛔ <b>Объявление снято с публикации.</b>"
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


@router.message(F.text.startswith("/"))
async def unknown_command(message: Message) -> None:
    await message.answer("Не знаю такой команды. Всё, что я умею, — в «❓ Помощь» или по кнопкам ниже 👇", reply_markup=main_menu())


@router.message(F.text & ~F.text.in_(MENU_BUTTONS) & ~F.text.startswith("/"))
@router.message(F.caption)
async def any_text(message: Message, user: User, rt: Runtime, monitor: Monitor, settings: Settings,
                   state: FSMContext) -> None:
    """Любой текст: если в нём ссылка Авито/Дрома — понимаем, что с ней делать."""
    text = message.text or message.caption or ""
    url = sites.find_url(text)
    if not url:
        from .wizard import WZ, start_quick
        phrase = " ".join(text.split())[:100]
        # «камри от 2018 до 2 млн новосиб» — сразу готовое отслеживание на экране проверки
        if message.text and "://" not in phrase and await start_quick(message, state, rt, user, phrase, force=False):
            return
        kb = None
        if message.text and 2 < len(phrase) <= 60 and "://" not in phrase and not phrase.endswith("?"):
            await state.update_data(quick_text=phrase)
            kb = InlineKeyboardBuilder().row(InlineKeyboardButton(
                text=f"🔎 Отслеживать «{phrase[:35]}» на Авито", callback_data=WZ(a="quick").pack())).as_markup()
        await message.answer("🤔 Не уверен, что понял. Я умею:\n"
                             "• искать по фразе: <code>iphone 13 до 50к москва</code>, <code>камри от 2018 до 2 млн</code>\n"
                             "• следить за <b>выдачей</b> по ссылке с Авито или Дрома\n"
                             "• разбирать <b>объявление</b> по ссылке и готовить вопросы продавцу\n"
                             "• собирать отслеживание кнопками: «➕ Новое отслеживание»",
                             reply_markup=kb or main_menu())
        return
    _, kind = sites.classify(url)
    if kind == "item":
        await analyze_link(message, user, url, monitor, settings)
    elif kind == "search":
        await add_search(message, user, url, rt)
    else:
        await message.answer("Не понял, что это за ссылка. Пришлите ссылку на выдачу или на объявление.")

