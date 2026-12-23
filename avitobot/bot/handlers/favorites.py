"""⭐ Избранное: этап сделки, цель по цене, заметка и напоминание у каждого объявления."""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ...actions import days_seen, deal_context, judge_for, looked_keys, purchase, set_running
from ...analysis.bargain import bargain
from ...analysis.checklist import CAR_CHECKS, find_vin, steps_for
from ...config import Settings
from ...db import repo
from ...db.models import Favorite, Item, Search, User
from ...deals import ACTIVE, REMINDERS, STAGES, remind_at, stage_label
from ...monitor.filters import parse_price_range
from ...runtime import Runtime
from ..callbacks import DealCB, FavCB, ItemCB, SafeCB
from ..cards import COPY_LIMIT, fit, money
from ..keyboards import BTN_FAV, MENU_BUTTONS, cancel_menu, main_menu
from .home import app_button
from .start import _ago

router = Router(name="favorites")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
NOTE_LIMIT = 500


class DealForm(StatesGroup):
    note = State()
    target = State()


def _b(text: str, a: str, fid: int = 0, v: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=DealCB(a=a, id=fid, v=v).pack())


def local_time(dt: datetime, settings: Settings) -> str:
    return dt.replace(tzinfo=timezone.utc).astimezone(settings.tz).strftime("%d.%m в %H:%M")


def price_change(f: Favorite) -> str:
    if not f.first_price or not f.price or f.price == f.first_price:
        return ""
    diff = round((f.price - f.first_price) / f.first_price * 100)
    return f" ({'📉 ' if diff < 0 else '📈 +'}{diff}%)".replace("-", "−")


# --------------------------------------------------------------- список

async def favorites_view(user: User, rt: Runtime) -> tuple[str, InlineKeyboardMarkup | None]:
    favs = await repo.list_favorites(user.id)
    if not favs:
        return ("⭐ <b>Избранное пусто</b>\nНажмите «⭐ В избранное» под любым объявлением — я буду следить за ним и сообщу, "
                "если цена снизится или его снимут с публикации. Здесь же удобно вести сделку: кому написали, "
                "с кем договорились, до какой цены ждёте."), None
    shown = favs[:40]
    lines = ["⭐ <b>Избранное</b>\n<i>Слежу за ценой каждого. Нажмите номер — этап, цель, заметка, напоминание.</i>"]
    kb = InlineKeyboardBuilder()
    app = app_button(rt, query="?tab=deals")
    if app:
        kb.row(app)
    number = {f.id: n for n, f in enumerate(shown, 1)}
    for stage in STAGES:
        group = [f for f in shown if (f.stage or "watch") == stage]
        if group:
            lines.append(f"\n<b>{stage_label(stage)}</b>")
        for f in group:
            marks = ("🎯" if f.target_price else "") + ("⏰" if f.remind_at else "") + ("📝" if f.note else "")
            lines.append(f"{number[f.id]}. {'⛔ ' if f.gone else ''}<a href=\"{escape(f.url)}\">{escape(f.title[:60])}</a> — "
                         f"{money(f.price)}{price_change(f)}" + (f" {marks}" if marks else "") + (" · <i>снято</i>" if f.gone else ""))
    buttons = [_b(str(n), "open", f.id) for n, f in enumerate(shown, 1)]
    for i in range(0, len(buttons), 8):
        kb.row(*buttons[i:i + 8])
    if any(f.gone for f in favs):
        kb.row(InlineKeyboardButton(text="🧹 Убрать снятые", callback_data=FavCB(action="clean", id=0).pack()))
    return fit(lines, more="…"), kb.as_markup()


async def _edit(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):                # уведомление с фото текстом не заменить — отвечаем новым сообщением
            await cb.message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


@router.message(Command("favorites"))
@router.message(F.text == BTN_FAV)
async def cmd_favorites(message: Message, user: User, rt: Runtime, state: FSMContext) -> None:
    await state.clear()
    text, kb = await favorites_view(user, rt)
    await message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


@router.callback_query(FavCB.filter())
async def cb_fav_action(cb: CallbackQuery, callback_data: FavCB, user: User, rt: Runtime, settings: Settings) -> None:
    """«⭐ Открыть сделку» под уведомлением, «Убрать снятые» и крестики на списках прошлых версий."""
    if callback_data.action == "open":
        f = await repo.get_favorite(user.id, callback_data.id)
        if f is None:
            await cb.answer("Этого объявления уже нет в избранном", show_alert=True)
            return
        await cb.answer()                                  # само уведомление не трогаем: в нём новая цена
        text, kb = deal_view(f, settings, await _pk(user, f))
        await cb.message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
        return
    if callback_data.action == "clean":
        for f in await repo.list_favorites(user.id):
            if f.gone:
                await repo.remove_favorite(user.id, f.id)
    elif callback_data.action == "del":
        await repo.remove_favorite(user.id, callback_data.id)
    await cb.answer("Удалено из избранного")
    await _edit(cb, *await favorites_view(user, rt))


# --------------------------------------------------------------- одно избранное

def deal_view(f: Favorite, settings: Settings, pk: int | None = None) -> tuple[str, InlineKeyboardMarkup]:
    lines = [f"⭐ <b>{escape(f.title)}</b>", f"💰 <b>{money(f.price)}</b>{price_change(f)}"]
    if f.gone:
        lines.append("⛔ Снято с публикации")
    elif f.reserved:
        lines.append("⏳ Забронировано — напишу, если бронь снимут")
    lines.append(f"Этап: <b>{stage_label(f.stage)}</b>")
    if f.target_price:
        lines.append(f"🎯 Жду цену до <b>{money(f.target_price)}</b>")
    if f.remind_at:
        lines.append(f"⏰ Напомню {local_time(f.remind_at, settings)}")
    if f.note:
        lines.append(f"📝 {escape(f.note)}")
    if looked_keys(f):
        lines.append(f"📋 Осмотр: проверено {len(looked_keys(f))}")
    lines.append(f"<i>Цену проверял {_ago(f.checked_at)}</i>")
    kb = InlineKeyboardBuilder()
    stages = [_b(("• " if f.stage == k else "") + f"{icon} {title}", "stage", f.id, k) for k, (icon, title) in STAGES.items()]
    kb.row(*stages[:3])
    kb.row(*stages[3:])
    if f.stage in ACTIVE and not f.gone:
        kb.row(_b("🎯 Ждать цену", "target", f.id), _b("⏰ Напомнить", "remind", f.id), _b("📝 Заметка", "note", f.id))
        kb.row(_b("📋 Что проверить", "look", f.id), InlineKeyboardButton(text="🛡 Не обман ли?", callback_data=SafeCB(a="ask").pack()))
    else:
        kb.row(_b("📝 Заметка", "note", f.id))
    if pk is not None and not f.gone:
        kb.row(InlineKeyboardButton(text="💬 Вопросы продавцу", callback_data=ItemCB(action="q", pk=pk).pack()),
               InlineKeyboardButton(text="🤝 Как торговаться", callback_data=ItemCB(action="deal", pk=pk).pack()))
    kb.row(InlineKeyboardButton(text="🔗 Открыть", url=f.url), _b("❌ Убрать", "del", f.id), _b("⬅️ Список", "list"))
    return "\n".join(lines), kb.as_markup()


async def checklist_view(user: User, f: Favorite) -> tuple[str, InlineKeyboardMarkup]:
    """📋 Что проверить на встрече: шаги с галочками, а для машины — бесплатные базы."""
    listing, category, _ = await deal_context(user, f)
    steps, done = steps_for(listing, category), looked_keys(f)
    n = sum(1 for s in steps if s.key in done)
    lines = [f"📋 <b>Что проверить на встрече</b>\n{escape(f.title[:80])}\nПроверено {n} из {len(steps)}\n"]
    lines += [f"{'✅' if s.key in done else f'{i}.'} <b>{escape(s.text)}</b>\n<i>{escape(s.how)}</i>" for i, s in enumerate(steps, 1)]
    kb = InlineKeyboardBuilder()
    marks = [_b(f"✅ {i}" if s.key in done else str(i), "tick", f.id, s.key) for i, s in enumerate(steps, 1)]
    for i in range(0, len(marks), 4):
        kb.row(*marks[i:i + 4])
    if listing.site == "drom" or category == "auto":
        vin = find_vin(listing)
        if vin:
            kb.row(InlineKeyboardButton(text=f"📋 VIN {vin}", copy_text=CopyTextButton(text=vin)))
        for title, url in CAR_CHECKS:
            kb.row(InlineKeyboardButton(text=f"🔎 {title}", url=url))
    kb.row(_b("⬅️ К сделке", "open", f.id))
    return fit(lines), kb.as_markup()


async def _bought_view(user: User, f: Favorite, settings: Settings) -> tuple[str, InlineKeyboardMarkup]:
    p = await purchase(user, f, settings)
    lines = ["🎉 <b>С покупкой!</b>"]
    if p.saved:
        lines.append(f"Вышло на <b>{money(p.saved)}</b> дешевле, {p.versus}.")
    kb = InlineKeyboardBuilder()
    if p.searches:
        lines.append("\nБольше не искать такое?")
        for s in p.searches[:5]:
            kb.row(_b(f"⏸ Остановить «{s.name[:40]}»", "halt", f.id, str(s.id)))
    return "\n".join(lines), kb.as_markup()


async def _congratulate(cb: CallbackQuery, user: User, f: Favorite, settings: Settings) -> None:
    text, kb = await _bought_view(user, f, settings)
    await cb.message.answer(text, reply_markup=kb)


async def _pk(user: User, f: Favorite) -> int | None:
    row = (await repo.items_by_ids(user.id, [f.item_id])).get(f.item_id)
    return row[0].id if row else None


async def _show(cb: CallbackQuery, user: User, fid: int, settings: Settings, note: str = "") -> None:
    f = await repo.get_favorite(user.id, fid)
    if f is None:
        await cb.answer("Этого объявления уже нет в избранном", show_alert=True)
        return
    await cb.answer(note)
    await _edit(cb, *deal_view(f, settings, await _pk(user, f)))


@router.callback_query(DealCB.filter())
async def cb_deal(cb: CallbackQuery, callback_data: DealCB, user: User, rt: Runtime, settings: Settings, state: FSMContext) -> None:
    a, fid, v = callback_data.a, callback_data.id, callback_data.v
    if a == "list":
        await cb.answer()
        await _edit(cb, *await favorites_view(user, rt))
        return
    f = await repo.get_favorite(user.id, fid)
    if f is None:
        await cb.answer("Этого объявления уже нет в избранном", show_alert=True)
        return
    if a == "open":
        await _show(cb, user, fid, settings)
    elif a == "stage" and v in STAGES:
        # сделка закрыта — ждать цену и напоминать больше незачем
        await repo.update_favorite(fid, stage=v, **({} if v in ACTIVE else {"remind_at": None, "target_price": None}))
        await _show(cb, user, fid, settings, stage_label(v))
        if v == "bought" and f.stage != "bought":
            await _congratulate(cb, user, f, settings)
    elif a == "look":
        await cb.answer()
        await _edit(cb, *await checklist_view(user, f))
    elif a == "tick":
        keys = looked_keys(f)
        await repo.update_favorite(fid, looked=",".join([k for k in keys if k != v] if v in keys else [*keys, v[:12]]))
        await cb.answer()
        f = await repo.get_favorite(user.id, fid)
        if f:
            await _edit(cb, *await checklist_view(user, f))
    elif a == "halt" and v.isdigit():
        s = await repo.get_search(int(v), user.id)
        if s:
            await set_running(s, False)
        await cb.answer("⏸ Больше не ищу" if s else "Этого отслеживания уже нет")
        await _edit(cb, *await _bought_view(user, f, settings))
    elif a == "del":
        await repo.remove_favorite(user.id, fid)
        await cb.answer("Убрал из избранного")
        await _edit(cb, *await favorites_view(user, rt))
    elif a == "remind":
        kb = InlineKeyboardBuilder()
        for key, title in REMINDERS.items():
            kb.button(text=title.capitalize(), callback_data=DealCB(a="rem", id=fid, v=key))
        kb.adjust(2)
        kb.row(*([_b("🔕 Не напоминать", "rem", fid, "off")] if f.remind_at else []), _b("⬅️ Назад", "open", fid))
        await cb.answer()
        await _edit(cb, f"⏰ <b>Когда напомнить?</b>\n{escape(f.title)}", kb.as_markup())
    elif a == "rem" and (v == "off" or v in REMINDERS):
        at = None
        if v != "off":
            at = remind_at(v, datetime.now(settings.tz)).astimezone(timezone.utc).replace(tzinfo=None)
        await repo.update_favorite(fid, remind_at=at)
        await _show(cb, user, fid, settings, "⏰ Напомню " + REMINDERS[v] if at else "🔕 Не напомню")
    elif a in {"note", "target"}:
        await state.set_state(DealForm.note if a == "note" else DealForm.target)
        await state.update_data(fav_id=fid)
        await cb.answer()
        await cb.message.answer(
            (f"📝 Напишите заметку к «{escape(f.title[:80])}»: о чём договорились, телефон, адрес."
             if a == "note" else
             f"🎯 До какой цены ждать? Сейчас {money(f.price)}. Напишу, как только цена опустится, например <code>40000</code>")
            + "\nУбрать — <code>-</code>", reply_markup=cancel_menu())
    else:
        await cb.answer()


@router.message(StateFilter(DealForm), F.text, ~F.text.in_(MENU_BUTTONS))
async def deal_input(message: Message, state: FSMContext, user: User, settings: Settings) -> None:
    f = await repo.get_favorite(user.id, (await state.get_data()).get("fav_id") or 0)
    if f is None:
        await state.clear()
        await message.answer("Этого объявления уже нет в избранном.", reply_markup=main_menu())
        return
    text = message.text.strip()
    reset = text in {"-", "—", "нет"}
    if await state.get_state() == DealForm.note.state:
        await repo.update_favorite(f.id, note="" if reset else text[:NOTE_LIMIT])
        done = "📝 Заметку убрал" if reset else "📝 Записал"
    else:
        try:
            lo, hi = (None, None) if reset else parse_price_range(text, car=f.item_id.startswith("d"))
        except ValueError:
            await message.answer("Не понял цену. Напишите число, например <code>40000</code> или <code>40к</code>")
            return
        target = hi or lo
        if target and f.price and target >= f.price:
            await message.answer(f"Цена уже {money(f.price)}. Напишите сумму меньше — до которой стоит подождать.")
            return
        await repo.update_favorite(f.id, target_price=target)
        done = f"🎯 Напишу, когда цена будет до {money(target)}" if target else "🎯 Цель убрал"
    await state.clear()
    await message.answer(done, reply_markup=main_menu())
    f = await repo.get_favorite(user.id, f.id)
    if f:
        text, kb = deal_view(f, settings, await _pk(user, f))
        await message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


# --------------------------------------------------------------- 🤝 торг

@router.callback_query(ItemCB.filter(F.action == "deal"))
async def cb_bargain(cb: CallbackQuery, callback_data: ItemCB, user: User, settings: Settings) -> None:
    row: tuple[Item, Search] | None = await repo.get_item(callback_data.pk)
    if not row or row[1].user_id != user.id:
        await cb.answer("Объявление уже удалено из базы", show_alert=True)
        return
    item, search = row
    listing = repo.item_to_listing(item)
    market = (await judge_for(item, search, user, settings)).market(listing)
    b = bargain(listing, market, days_seen(item), item.first_price, user.signature)
    if b is None:
        await cb.answer("Цена не указана — торговаться пока не от чего", show_alert=True)
        return
    await cb.answer()
    lines = [f"🤝 <b>Как торговаться</b>\n{escape(listing.title)} — {money(listing.price)}\n",
             f"Начните с <b>{money(b.offer)}</b> (−{b.percent}%)",
             f"Хороший итог — до <b>{money(b.aim)}</b>",
             f"Шанс на скидку: <b>{b.chance}</b>\n",
             *[f"• {escape(r)}" for r in b.reasons],
             f"\n📨 <b>Готовое сообщение</b>\n<pre>{escape(b.message)}</pre>"]
    kb = InlineKeyboardBuilder()
    if len(b.message) <= COPY_LIMIT:
        kb.row(InlineKeyboardButton(text="📋 Скопировать", copy_text=CopyTextButton(text=b.message)))
    kb.row(InlineKeyboardButton(text="🔗 Открыть объявление", url=item.url))
    await cb.message.answer(fit(lines), reply_markup=kb.as_markup(), link_preview_options=NO_PREVIEW)
