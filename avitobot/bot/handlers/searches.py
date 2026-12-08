from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message

from ...analysis.questions import fmt_price
from ...avito.urls import find_avito_url, is_item_url, is_search_url, normalize_search_url, suggest_search_name
from ...config import Settings
from ...db import repo
from ...db.models import Search, User
from ...monitor.filters import parse_price_range, parse_words
from ...monitor.service import Monitor
from ..callbacks import SearchCB
from ..keyboards import (
    BTN_NEW,
    BTN_SEARCHES,
    MARKET_STEPS,
    MENU_BUTTONS,
    cancel_menu,
    confirm_delete,
    fmt_interval,
    interval_picker,
    main_menu,
    search_card,
    searches_list,
)
from .start import _ago

router = Router(name="searches")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


class NewSearch(StatesGroup):
    url = State()


class EditSearch(StatesGroup):
    price = State()
    words_in = State()
    words_out = State()
    rename = State()
    relink = State()


def search_text(s: Search) -> str:
    status = "🟢 активен" if s.is_active else "⏸ на паузе"
    if s.is_active and s.error_streak:
        status = f"🟠 ошибки ({s.error_streak} подряд)"
    price = "любая"
    if s.min_price and s.max_price:
        price = f"{fmt_price(s.min_price)} – {fmt_price(s.max_price)} ₽"
    elif s.min_price:
        price = f"от {fmt_price(s.min_price)} ₽"
    elif s.max_price:
        price = f"до {fmt_price(s.max_price)} ₽"
    lines = [
        f"🔎 <b>{escape(s.name)}</b>",
        f"Статус: {status}",
        f"Интервал: каждые {fmt_interval(s.interval)}",
        f"💰 Цена: {price}",
        f"✅ Нужные слова: {escape(s.include_words) or '—'}",
        f"🚫 Стоп-слова: {escape(s.exclude_words) or '—'}",
        f"🔥 Только дешевле рынка: {'на ' + str(s.below_market) + '%' if s.below_market else 'выкл'}",
        "",
        f"Проверок: {s.checks} · последняя {_ago(s.last_check_at)} · в выдаче {s.last_count}",
        f"Найдено новых: {s.found}",
    ]
    if s.last_error:
        lines.append(f"⚠️ {escape(s.last_error[:200])}")
    lines.append(f"\n<code>{escape(s.url)}</code>")
    return "\n".join(lines)


async def _show_list(target: Message, user: User, edit: bool = False) -> None:
    searches = await repo.list_searches(user.id)
    if not searches:
        text = ("У вас пока нет поисков.\n\nПришлите ссылку на выдачу Авито (город + категория + фильтры) "
                "или нажмите «➕ Добавить поиск».")
    else:
        text = f"🔎 <b>Ваши поиски</b> ({len(searches)}):"
    kb = searches_list(searches)
    if edit:
        try:
            await target.edit_text(text, reply_markup=kb)
            return
        except TelegramBadRequest:
            pass
    await target.answer(text, reply_markup=kb)


@router.message(Command("searches"))
@router.message(F.text == BTN_SEARCHES)
async def cmd_searches(message: Message, user: User, state: FSMContext) -> None:
    await state.clear()
    await _show_list(message, user)


@router.message(Command("new"))
@router.message(F.text == BTN_NEW)
async def cmd_new(message: Message, state: FSMContext) -> None:
    await state.set_state(NewSearch.url)
    await message.answer(
        "Пришлите ссылку на выдачу Авито.\n\n"
        "Как получить: откройте avito.ru → выберите город, категорию, фильтры (цена, состояние, доставка…) → "
        "скопируйте адрес страницы.\n<i>Сортировку «по дате» поставлю сам.</i>",
        reply_markup=cancel_menu())


@router.callback_query(SearchCB.filter(F.action == "new"))
async def cb_new(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await cmd_new(cb.message, state)


async def add_search(message: Message, user: User, url: str, settings: Settings, monitor: Monitor) -> None:
    if await repo.count_searches(user.id) >= settings.MAX_SEARCHES_PER_USER:
        await message.answer(f"Достигнут лимит: {settings.MAX_SEARCHES_PER_USER} поисков. Удалите ненужный.",
                             reply_markup=main_menu())
        return
    clean = normalize_search_url(url)
    for existing in await repo.list_searches(user.id):
        if existing.url == clean:
            await message.answer("Такой поиск уже есть 👇", reply_markup=main_menu())
            await message.answer(search_text(existing), reply_markup=search_card(existing),
                                 link_preview_options=NO_PREVIEW)
            return
    interval = max(settings.DEFAULT_INTERVAL, settings.MIN_INTERVAL)
    search = await repo.create_search(user.id, suggest_search_name(clean), clean, interval)
    await message.answer(
        f"✅ Поиск «{escape(search.name)}» добавлен.\n⏳ Сейчас проверю выдачу и запомню текущие объявления — "
        "после этого буду присылать только новые.\n\nНиже можно настроить фильтры 👇",
        reply_markup=main_menu())
    await message.answer(search_text(search), reply_markup=search_card(search), link_preview_options=NO_PREVIEW)


@router.message(NewSearch.url, F.text, ~F.text.in_(MENU_BUTTONS))
async def new_search_url(message: Message, state: FSMContext, user: User, settings: Settings,
                         monitor: Monitor) -> None:
    url = find_avito_url(message.text)
    if not url:
        await message.answer("Это не похоже на ссылку Авито. Пришлите адрес вида https://www.avito.ru/moskva/…")
        return
    if is_item_url(url):
        await message.answer("Это ссылка на одно объявление, а нужна ссылка на <b>выдачу</b> (список объявлений). "
                             "Откройте категорию или поиск и скопируйте адрес.")
        return
    if not is_search_url(url):
        await message.answer("Не получилось распознать выдачу. Скопируйте адрес страницы со списком объявлений.")
        return
    await state.clear()
    await add_search(message, user, url, settings, monitor)


# --------------------------------------------------------------- карточка поиска

async def _own(cb: CallbackQuery, user: User, search_id: int) -> Search | None:
    search = await repo.get_search(search_id, user.id)
    if not search:
        await cb.answer("Поиск не найден", show_alert=True)
    return search


async def _render(cb: CallbackQuery, search_id: int, note: str | None = None) -> None:
    s = await repo.get_search(search_id)
    if not s:
        return
    try:
        await cb.message.edit_text(search_text(s), reply_markup=search_card(s), link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass
    await cb.answer(note or "")


@router.callback_query(SearchCB.filter(F.action == "list"))
async def cb_list(cb: CallbackQuery, user: User) -> None:
    await cb.answer()
    await _show_list(cb.message, user, edit=True)


@router.callback_query(SearchCB.filter(F.action == "open"))
async def cb_open(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    if await _own(cb, user, callback_data.id):
        await _render(cb, callback_data.id)


@router.callback_query(SearchCB.filter(F.action == "toggle"))
async def cb_toggle(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    fields = {"is_active": not s.is_active}
    if not s.is_active:
        fields.update(next_check_at=repo.utcnow(), error_streak=0)
    await repo.update_search(s.id, **fields)
    await _render(cb, s.id, "▶️ Запущен" if not s.is_active else "⏸ На паузе")


@router.callback_query(SearchCB.filter(F.action == "check"))
async def cb_check(cb: CallbackQuery, callback_data: SearchCB, user: User, monitor: Monitor) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    if monitor.is_checking(s.id):
        await cb.answer("Проверка уже идёт…")
        return
    await cb.answer("⏳ Проверяю…")
    res = await monitor.check_now(s.id)
    if res.ok:
        if res.first_run:
            note = f"Запомнил {res.total} объявлений"
        else:
            note = f"В выдаче {res.total}, новых {res.new}, отправлено {res.sent}"
            if res.skipped:
                note += " · отсеяно: " + ", ".join(f"{k} {v}" for k, v in res.skipped.items())
    else:
        note = f"Ошибка: {res.error}"
    await _render(cb, s.id)
    await cb.message.answer(f"🔄 {escape(s.name)}: {escape(note)}")


@router.callback_query(SearchCB.filter(F.action == "interval"))
async def cb_interval(cb: CallbackQuery, callback_data: SearchCB, user: User, settings: Settings) -> None:
    s = await _own(cb, user, callback_data.id)
    if s:
        await cb.message.edit_reply_markup(reply_markup=interval_picker(s, settings.MIN_INTERVAL))
        await cb.answer("Как часто проверять?")


@router.callback_query(SearchCB.filter(F.action == "setint"))
async def cb_setint(cb: CallbackQuery, callback_data: SearchCB, user: User, settings: Settings) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    value = max(callback_data.v, settings.MIN_INTERVAL)
    await repo.update_search(s.id, interval=value)
    await _render(cb, s.id, f"Интервал: {fmt_interval(value)}")


@router.callback_query(SearchCB.filter(F.action == "market"))
async def cb_market(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    idx = MARKET_STEPS.index(s.below_market) if s.below_market in MARKET_STEPS else 0
    value = MARKET_STEPS[(idx + 1) % len(MARKET_STEPS)]
    await repo.update_search(s.id, below_market=value)
    await _render(cb, s.id, f"Присылать только дешевле рынка на {value}%+" if value else "Присылать все новые")


@router.callback_query(SearchCB.filter(F.action == "del"))
async def cb_del(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    s = await _own(cb, user, callback_data.id)
    if s:
        await cb.message.edit_reply_markup(reply_markup=confirm_delete(s))
        await cb.answer("Точно удалить?")


@router.callback_query(SearchCB.filter(F.action == "delok"))
async def cb_delok(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    await repo.delete_search(s.id)
    await cb.answer("Удалено")
    await _show_list(cb.message, user, edit=True)


PROMPTS = {
    "price": (EditSearch.price, "💰 Пришлите диапазон цен, например:\n<code>5000-20000</code>, <code>от 5000</code>, "
                                "<code>до 20к</code>\nЧтобы убрать ограничение — <code>-</code>"),
    "words_in": (EditSearch.words_in, "✅ Пришлите слова через запятую — уведомление придёт, только если в названии "
                                      "или описании есть <b>хотя бы одно</b>:\n<code>iphone 13, iphone 14</code>\n"
                                      "Сбросить — <code>-</code>"),
    "words_out": (EditSearch.words_out, "🚫 Пришлите стоп-слова через запятую — такие объявления не придут:\n"
                                        "<code>копия, разбит, на запчасти, обмен, витрина</code>\nСбросить — <code>-</code>"),
    "rename": (EditSearch.rename, "✏️ Пришлите новое название поиска"),
    "relink": (EditSearch.relink, "🔗 Пришлите новую ссылку на выдачу. История объявлений этого поиска будет "
                                  "сброшена, первая проверка снова «запомнит» выдачу."),
}


@router.callback_query(SearchCB.filter(F.action.in_(PROMPTS.keys())))
async def cb_prompt(cb: CallbackQuery, callback_data: SearchCB, user: User, state: FSMContext) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    st, text = PROMPTS[callback_data.action]
    await state.set_state(st)
    await state.update_data(search_id=s.id)
    await cb.answer()
    await cb.message.answer(text, reply_markup=cancel_menu())


async def _finish_edit(message: Message, state: FSMContext, search_id: int, note: str) -> None:
    await state.clear()
    s = await repo.get_search(search_id)
    await message.answer(note, reply_markup=main_menu())
    if s:
        await message.answer(search_text(s), reply_markup=search_card(s), link_preview_options=NO_PREVIEW)


@router.message(StateFilter(EditSearch), F.text, ~F.text.in_(MENU_BUTTONS))
async def edit_value(message: Message, state: FSMContext, user: User) -> None:
    data = await state.get_data()
    search_id = data.get("search_id")
    s = await repo.get_search(search_id, user.id) if search_id else None
    if not s:
        await state.clear()
        await message.answer("Поиск не найден.", reply_markup=main_menu())
        return
    current = await state.get_state()
    text = message.text.strip()
    reset = text in {"-", "—", "нет", "сброс"}

    if current == EditSearch.price.state:
        try:
            lo, hi = parse_price_range(text)
        except ValueError:
            await message.answer("Не понял диапазон. Пример: <code>5000-20000</code>")
            return
        await repo.update_search(s.id, min_price=lo, max_price=hi)
        await _finish_edit(message, state, s.id, "💰 Диапазон цен сохранён")
    elif current == EditSearch.words_in.state:
        words = "" if reset else ", ".join(parse_words(text))[:500]
        await repo.update_search(s.id, include_words=words)
        await _finish_edit(message, state, s.id, "✅ Нужные слова сохранены")
    elif current == EditSearch.words_out.state:
        words = "" if reset else ", ".join(parse_words(text))[:500]
        await repo.update_search(s.id, exclude_words=words)
        await _finish_edit(message, state, s.id, "🚫 Стоп-слова сохранены")
    elif current == EditSearch.rename.state:
        await repo.update_search(s.id, name=text[:60] or s.name)
        await _finish_edit(message, state, s.id, "✏️ Название изменено")
    elif current == EditSearch.relink.state:
        url = find_avito_url(text)
        if not url or not is_search_url(url):
            await message.answer("Нужна ссылка на выдачу Авито (список объявлений).")
            return
        await repo.delete_search(s.id)
        new = await repo.create_search(user.id, s.name, normalize_search_url(url), s.interval)
        await repo.update_search(new.id, min_price=s.min_price, max_price=s.max_price,
                                 include_words=s.include_words, exclude_words=s.exclude_words,
                                 below_market=s.below_market)
        await _finish_edit(message, state, new.id, "🔗 Ссылка обновлена, первая проверка запомнит выдачу")
