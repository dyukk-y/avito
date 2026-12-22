"""🏠 Главное: что происходит прямо сейчас, идеи для старта, «💹 Сколько стоит?» и вход в приложение."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ... import sites
from ...actions import Estimate, draft_from_text, estimate
from ...avito.parser import BlockedError
from ...db import repo
from ...db.models import User
from ...deals import ACTIVE
from ...monitor.service import Monitor
from ...runtime import Runtime
from ..callbacks import DealCB, HomeCB, SearchCB
from ..cards import fit, money
from ..keyboards import BTN_HOME, BTN_PRICE, MENU_BUTTONS, cancel_menu, main_menu
from .wizard import WZ, start_quick

log = logging.getLogger(__name__)
router = Router(name="home")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
SPARK = "▁▂▃▄▅▆▇█"

IDEAS = ["iphone 14 до 50к", "playstation 5 до 40к", "macbook air m1 до 60к", "камри от 2018 до 2.5 млн",
         "солярис до 900 автомат", "велосипед до 20к", "диван до 15к", "видеокарта rtx 4060"]


class PriceForm(StatesGroup):
    query = State()


def app_button(rt: Runtime, text: str = "📱 Открыть приложение", query: str = "") -> InlineKeyboardButton | None:
    url = rt.settings.app_url
    return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url + query)) if url else None


# --------------------------------------------------------------- 🏠 сводка

async def home_view(user: User, rt: Runtime, monitor: Monitor) -> tuple[str, InlineKeyboardMarkup]:
    searches = await repo.list_searches(user.id)
    kb = InlineKeyboardBuilder()
    app = app_button(rt)
    if app:
        kb.row(app)
    if not searches:
        for i, idea in enumerate(IDEAS):
            kb.button(text=idea, callback_data=HomeCB(a="idea", v=i))
        kb.adjust(*([1] if app else []), 2)
        kb.row(InlineKeyboardButton(text="🧭 Собрать кнопками", callback_data=SearchCB(action="new").pack()),
               InlineKeyboardButton(text="💹 Сколько стоит?", callback_data=HomeCB(a="price").pack()))
        return ("🏠 <b>С чего начнём?</b>\n\n"
                "<b>Напишите, что ищете</b>, обычными словами — товар, цену, город:\n"
                "<code>iphone 13 до 50к москва</code>\n\n"
                "Бот покажет, как он вас понял, и начнёт следить: новые объявления придут сюда, а перекупы, копии и "
                "мошенники — нет.\n\nИли попробуйте готовую идею 👇", kb.as_markup())

    day = repo.utcnow() - timedelta(hours=24)
    cards = await monitor.shelf.all_cards(user, searches)
    fresh = [c for c in cards if c.new and c.ok and c.first_seen >= day]
    junk = sum(1 for c in cards if not c.ok and c.first_seen >= day)
    active = sum(1 for s in searches if s.is_active)
    broken = [s for s in searches if s.is_active and s.error_streak >= 3]
    lines = ["🏠 <b>Главное</b>\n",
             f"🔎 Отслеживаний работает: <b>{active}</b> из {len(searches)}",
             f"🆕 Новых за сутки: <b>{len(fresh)}</b>" + (f" · 🧹 отсеяно {junk}" if junk else "")]
    drops = [c for c in cards if c.ok and c.drop >= 3 and c.last_seen >= day]
    if drops:
        lines.append(f"📉 Подешевели и ещё продаются: <b>{len(drops)}</b>")
    favs = await repo.list_favorites(user.id)
    deals = [f for f in favs if f.stage in ACTIVE and not f.gone]
    if deals:
        lines.append(f"⭐ В избранном в работе: <b>{len(deals)}</b>")
    best = sorted(fresh, key=lambda c: -c.score)[:3]
    if best:
        lines.append("\n🏆 <b>Лучшее за сутки</b>")
        for c in best:
            gap = f" ({c.diff:+d}% к похожим)".replace("-", "−") if c.diff is not None else ""
            lines.append(f"<b>{c.score}</b> · <a href=\"{escape(c.url)}\">{escape(c.title[:50])}</a> — {money(c.price)}{gap}")
    elif not fresh:
        lines.append("\n<i>За сутки ничего нового. Пришлю сразу, как появится.</i>")
    for s in broken[:3]:
        lines.append(f"\n⚠️ «{escape(s.name)}» давно не проверяется: {escape(s.last_error[:120])}")
    kb.row(InlineKeyboardButton(text="🔎 Отслеживания", callback_data=SearchCB(action="list").pack()),
           InlineKeyboardButton(text="⭐ Избранное", callback_data=DealCB(a="list").pack()))
    kb.row(InlineKeyboardButton(text="➕ Новое", callback_data=SearchCB(action="new").pack()),
           InlineKeyboardButton(text="💹 Сколько стоит?", callback_data=HomeCB(a="price").pack()))
    kb.row(InlineKeyboardButton(text="🔄 Обновить", callback_data=HomeCB(a="show").pack()),
           InlineKeyboardButton(text="📊 Статус", callback_data=HomeCB(a="status").pack()),
           InlineKeyboardButton(text="❓ Помощь", callback_data=HomeCB(a="help").pack()))
    return fit(lines, more="…"), kb.as_markup()


async def show_home(message: Message, user: User, rt: Runtime, monitor: Monitor) -> None:
    text, kb = await home_view(user, rt, monitor)
    await message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


@router.message(Command("home"))
@router.message(F.text == BTN_HOME)
async def cmd_home(message: Message, user: User, rt: Runtime, monitor: Monitor, state: FSMContext) -> None:
    await state.clear()
    await show_home(message, user, rt, monitor)


@router.callback_query(HomeCB.filter())
async def cb_home(cb: CallbackQuery, callback_data: HomeCB, user: User, rt: Runtime, monitor: Monitor, state: FSMContext,
                  is_admin: bool) -> None:
    from .start import help_text, status_text
    a = callback_data.a
    if a == "show":
        await cb.answer("Обновил")
        text, kb = await home_view(user, rt, monitor)
        try:
            await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
        except TelegramBadRequest:
            pass                                                   # ничего не изменилось
    elif a == "idea" and callback_data.v < len(IDEAS):
        await cb.answer()
        await start_quick(cb.message, state, rt, user, IDEAS[callback_data.v])
    elif a == "price":
        await cb.answer()
        await ask_price(cb.message, state)
    elif a == "status":
        await cb.answer()
        await cb.message.answer(await status_text(user, monitor, is_admin))
    elif a == "probe" and is_admin and rt.settings.app_url:
        await cb.answer("Проверяю…")
        from ...web.server import probe  # веб-часть нужна только здесь
        await cb.message.answer(await probe(rt.settings.app_url, rt.settings.port), link_preview_options=NO_PREVIEW)
    elif a == "help":
        await cb.answer()
        await cb.message.answer(help_text(rt), reply_markup=main_menu())
    else:
        await cb.answer()


# --------------------------------------------------------------- 📱 приложение

APP_OFF = """📱 <b>Приложение пока не включено</b>

В нём лента с фото, графики цен и все настройки на одном экране. Боту нужен веб-адрес — на BotHost это одна галочка:

1. Откройте своего бота в панели → <b>Настройки</b>
2. Включите <b>«Использовать домен»</b>, оставьте автоматический адрес
3. Нажмите <b>«Задеплоить»</b> ещё раз

Кнопка приложения появится сама. Всё остальное и так работает прямо в чате."""


@router.message(Command("app"))
async def cmd_app(message: Message, rt: Runtime, is_admin: bool) -> None:
    app = app_button(rt)
    if app:
        kb = InlineKeyboardBuilder().row(app)
        if is_admin:
            kb.row(InlineKeyboardButton(text="🩺 Не открывается? Проверить", callback_data=HomeCB(a="probe").pack()))
        await message.answer("📱 Лента с фото, графики цен, избранное и все настройки — на одном экране.", reply_markup=kb.as_markup())
    else:
        await message.answer(APP_OFF if is_admin else "📱 Приложение не включено. Всё то же самое умеет чат — "
                                                      "начните с «🏠 Главное».")


# --------------------------------------------------------------- 💹 сколько это стоит

async def ask_price(message: Message, state: FSMContext) -> None:
    await state.set_state(PriceForm.query)
    await message.answer("💹 <b>Сколько это стоит?</b>\nНапишите товар или машину — посмотрю, что продают прямо сейчас, "
                         "и скажу, за сколько брать и за сколько продавать:\n"
                         "<code>iphone 13 128</code>, <code>камри 2018 автомат</code>, <code>ps5 казань</code>",
                         reply_markup=cancel_menu())


@router.message(Command("price"))
@router.message(F.text == BTN_PRICE)
async def cmd_price(message: Message, state: FSMContext, user: User, rt: Runtime, monitor: Monitor,
                    command: CommandObject | None = None) -> None:
    await state.clear()
    if command and command.args:
        await answer_price(message, state, user, rt, monitor, command.args)
    else:
        await ask_price(message, state)


@router.message(PriceForm.query, F.text, ~F.text.in_(MENU_BUTTONS))
async def price_query(message: Message, state: FSMContext, user: User, rt: Runtime, monitor: Monitor) -> None:
    await answer_price(message, state, user, rt, monitor, message.text)


async def answer_price(message: Message, state: FSMContext, user: User, rt: Runtime, monitor: Monitor, text: str) -> None:
    phrase = " ".join(text.split())[:100]
    d = None if sites.find_url(phrase) else draft_from_text(phrase, user, rt)
    if d is None:
        await message.answer("Напишите название товара, например <code>iphone 13 128</code>. Ссылку на объявление можно "
                             "прислать просто так — разберу его целиком.", reply_markup=main_menu())
        await state.clear()
        return
    await state.clear()
    wait = await message.answer(f"⏳ Смотрю, что продают по запросу «{escape(phrase)}»…", reply_markup=main_menu())
    try:
        e = await asyncio.wait_for(estimate(d, user, monitor), timeout=90)
        out = price_text(e)
    except BlockedError:
        e, out = None, f"⚠️ {sites.NAMES[d['site']]} сейчас ограничил доступ. Попробуйте через несколько минут."
    except LookupError:
        e, out = None, "🤷 Такой страницы на сайте нет. Попробуйте назвать товар проще."
    except Exception as exc:
        log.info("Оценка «%s» не удалась: %s", phrase, exc)
        e, out = None, "⚠️ Не удалось открыть выдачу. Попробуйте ещё раз чуть позже."
    try:
        await wait.delete()
    except TelegramBadRequest:
        pass
    kb = InlineKeyboardBuilder()
    if e:
        await state.update_data(quick_text=phrase)
        kb.row(InlineKeyboardButton(text="🔔 Следить за новыми", callback_data=WZ(a="quick").pack()),
               InlineKeyboardButton(text="🌐 Смотреть все", url=e.url))
    kb.row(InlineKeyboardButton(text="💹 Другой товар", callback_data=HomeCB(a="price").pack()))
    await message.answer(out, reply_markup=kb.as_markup(), link_preview_options=NO_PREVIEW)


def spark(prices: list[int], bins: int = 12) -> str:
    """Сколько объявлений в каждой ценовой ступеньке."""
    lo, hi = prices[0], prices[-1]
    if lo == hi:
        return SPARK[-1]
    counts = [0] * bins
    for p in prices:
        counts[min(bins - 1, int((p - lo) / (hi - lo) * bins))] += 1
    top = max(counts)
    return "".join(SPARK[round(n / top * (len(SPARK) - 1))] for n in counts)


def price_text(e: Estimate) -> str:
    lines = [f"💹 <b>{escape(e.name)}</b>"]
    if not e.total:
        return "\n".join([*lines, "", "Сейчас таких объявлений нет." if e.empty else
                          "Сайт отдал страницу без объявлений — возможно, решил, что вы робот. Попробуйте позже."])
    clean = len(e.prices)
    lines.append(f"Посмотрел {e.total} свежих объявлений, без шлака и с ценой — {clean}.\n")
    if e.stats:
        inner = [p for p in e.prices if e.stats.low * 0.4 <= p <= e.stats.high * 2.5] or e.prices
        lines += [f"Обычно просят <b>{money(e.stats.low)} – {money(e.stats.high)}</b>",
                  f"Медиана <b>{money(e.stats.median)}</b>",
                  f"<code>{spark(inner)}</code> от {money(inner[0])} до {money(inner[-1])}\n",
                  f"🛒 Купить выгодно — до <b>{money(int(e.stats.median * 0.88))}</b>",
                  f"🏷 Продать быстро — за <b>{money(e.stats.low)}</b>, не спеша — за <b>{money(e.stats.high)}</b>"]
    else:
        lines.append("Объявлений слишком мало, чтобы назвать цену честно." if clean else
                     "Нормальных объявлений с ценой среди них не нашлось.")
    if e.best:
        lines.append("\n🏆 <b>Лучшее сейчас</b>")
        for l, v in e.best[:5]:
            lines.append(f"<b>{v.score.value if v.score else '—'}</b> · <a href=\"{escape(l.url)}\">{escape(l.title[:55])}</a> — "
                         f"{money(l.price)}")
    return fit(lines, more="…")
