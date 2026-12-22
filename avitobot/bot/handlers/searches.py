from __future__ import annotations

import json
from datetime import timedelta
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, LinkPreviewOptions, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ... import sites
from ...analysis import junk as J
from ...analysis.price import compute_stats
from ...config import Settings
from ...db import repo
from ...db.models import Search, User
from ...monitor.filters import parse_price_range, parse_words
from ...monitor.service import Monitor
from ...prefs import junk_label, own_rules, search_is_auto, search_spec, site_prefs
from ...runtime import Runtime
from .. import wizard_logic as W
from ..callbacks import ItemCB, SearchCB
from ..cards import market_line, money
from ..keyboards import (
    BTN_SEARCHES,
    MARKET_STEPS,
    MENU_BUTTONS,
    SCORE_STEPS,
    cancel_menu,
    confirm_delete,
    filters_kb,
    fmt_interval,
    interval_picker,
    main_menu,
    search_card,
    searches_list,
)
from .start import _ago

router = Router(name="searches")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
SPARK = "▁▂▃▄▅▆▇█"


class EditSearch(StatesGroup):
    price = State()
    words_in = State()
    words_out = State()
    rename = State()


def search_text(s: Search) -> str:
    status = "🟢 работает" if s.is_active else "⏸ на паузе"
    if s.is_active and s.error_streak:
        status = f"🟠 ошибки ({s.error_streak} подряд), бот продолжает попытки"
    elif s.is_active and not s.initialized:
        status = "⏳ запускается"
    site = sites.NAMES.get(s.site or "avito", "Авито")
    lines = [f"{sites.ICONS.get(s.site or 'avito', '🟢')} <b>{escape(s.name)}</b> · {site}", f"Статус: {status}"]
    spec = W.from_json(s.spec)
    car = W.from_json(s.car_filters)
    if spec:
        lines.append(W.summary({**spec, "pmin": s.min_price, "pmax": s.max_price, "below": s.below_market, "car": car}, with_site=False))
    else:
        lines.append(f"💰 Цена: {W.price_label(s.min_price, s.max_price)}")
        if car:
            lines.append(f"⚙️ Авто: {escape(W.car_label(car))}")
        if s.below_market:
            lines.append(f"🔥 Только дешевле рынка на {s.below_market}%+")
    if s.min_score:
        lines.append(f"🏅 Только с оценкой от {s.min_score}")
    if s.include_words:
        lines.append(f"✅ Нужные слова: {escape(s.include_words[:200])}")
    if s.exclude_words:
        lines.append(f"🚫 Стоп-слова: {escape(s.exclude_words[:200])}")
    own = own_rules(s)
    junk = (f"свой — {J.LEVEL_TITLES[J.level_of(s.site or 'avito', own)]}" if own is not None
            else "как в настройках площадки")
    lines.append(f"🧹 Фильтр шлака: {junk}" + (f" · отсеяно {s.junk_total}" if s.junk_total else ""))
    lines.append(f"⏱ Проверка каждые {fmt_interval(s.interval)}" + (" · 🔕 без звука" if s.silent else ""))
    lines.append(f"\n📈 Проверок: {s.checks} · последняя {_ago(s.last_check_at)} · в выдаче {s.last_count}")
    lines.append(f"🆕 Прислано новых: <b>{s.found}</b>")
    if s.last_error:
        lines.append(f"⚠️ {escape(s.last_error[:200])}")
    return "\n".join(lines)


async def search_card_message(message: Message, s: Search) -> None:
    await message.answer(search_text(s), reply_markup=search_card(s), link_preview_options=NO_PREVIEW)


async def _show_list(target: Message, user: User, edit: bool = False) -> None:
    searches = await repo.list_searches(user.id)
    if not searches:
        text = ("🔎 <b>Отслеживаний пока нет</b>\n\nНажмите «➕ Новое отслеживание» — бот спросит, что искать, "
                "где и за сколько. Ссылки копировать не нужно.\n\n<i>Или просто пришлите ссылку на выдачу Авито/Дрома.</i>")
    else:
        active = sum(1 for s in searches if s.is_active)
        text = (f"🔎 <b>Ваши отслеживания</b>: {len(searches)}, работают {active}\n"
                "<i>Число справа — сколько новых объявлений уже прислано.</i>")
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


@router.callback_query(SearchCB.filter(F.action == "new"))
async def cb_new(cb: CallbackQuery, state: FSMContext, rt: Runtime, user: User) -> None:
    from .wizard import start_wizard
    await cb.answer()
    await start_wizard(cb.message, state, rt, user)


async def add_search(message: Message, user: User, url: str, rt: Runtime) -> None:
    """Добавляет отслеживание по готовой ссылке на выдачу."""
    if await repo.count_searches(user.id) >= rt.max_searches and not rt.is_admin(user.id):
        await message.answer(f"Достигнут лимит: {rt.max_searches} отслеживаний. Удалите ненужное.",
                             reply_markup=main_menu())
        return
    site = sites.site_of(url) or "avito"
    clean = sites.normalize_search(site, url)
    for existing in await repo.list_searches(user.id):
        if existing.url == clean:
            await message.answer("Такое отслеживание уже есть 👇", reply_markup=main_menu())
            await search_card_message(message, existing)
            return
    p = site_prefs(user, site, rt.settings)
    interval = max(int(p["interval"]), rt.min_interval)
    search = await repo.create_search(user.id, sites.suggest_name(site, clean), clean, interval, site=site,
                                      silent=bool(p["silent"]))
    await message.answer(
        f"✅ Отслеживание «{escape(search.name)}» добавлено.\n⏳ Сейчас проверю выдачу и запомню текущие объявления — "
        "дальше пришлю только новые.\n\nНастроить фильтры можно кнопками ниже 👇", reply_markup=main_menu())
    await search_card_message(message, search)


# --------------------------------------------------------------- карточка поиска

async def _own(cb: CallbackQuery, user: User, search_id: int) -> Search | None:
    search = await repo.get_search(search_id, user.id)
    if not search:
        await cb.answer("Отслеживание не найдено", show_alert=True)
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


@router.callback_query(SearchCB.filter(F.action.in_({"pauseall", "runall"})))
async def cb_all(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    run = callback_data.action == "runall"
    for s in await repo.list_searches(user.id):
        fields: dict = {"is_active": run}
        if run and not s.is_active:
            fields.update(next_check_at=repo.utcnow(), error_streak=0)
        await repo.update_search(s.id, **fields)
    await cb.answer("▶️ Все запущены" if run else "⏸ Все на паузе")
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
    fields: dict = {"is_active": not s.is_active}
    if not s.is_active:
        fields.update(next_check_at=repo.utcnow(), error_streak=0)
    await repo.update_search(s.id, **fields)
    await _render(cb, s.id, "▶️ Запущено" if not s.is_active else "⏸ На паузе")


@router.callback_query(SearchCB.filter(F.action == "silent"))
async def cb_silent(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    s = await _own(cb, user, callback_data.id)
    if s:
        await repo.update_search(s.id, silent=not s.silent)
        await _render(cb, s.id, "🔔 Уведомления со звуком" if s.silent else "🔕 Уведомления будут приходить без звука")


@router.callback_query(SearchCB.filter(F.action == "params"))
async def cb_params(cb: CallbackQuery, callback_data: SearchCB, user: User, state: FSMContext, rt: Runtime) -> None:
    from .wizard import edit_search_wizard
    s = await _own(cb, user, callback_data.id)
    if s:
        await cb.answer()
        await edit_search_wizard(cb.message, state, rt, user, s)


@router.callback_query(SearchCB.filter(F.action == "dup"))
async def cb_dup(cb: CallbackQuery, callback_data: SearchCB, user: User, state: FSMContext, rt: Runtime) -> None:
    from .wizard import load_filters, profile_junk, start_wizard
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    if await repo.count_searches(user.id) >= rt.max_searches and not rt.is_admin(user.id):
        await cb.answer(f"Лимит: {rt.max_searches} отслеживаний", show_alert=True)
        return
    d = W.from_json(s.spec) or {"site": s.site, "manual_url": s.url, "stop": []}
    d.update(pmin=s.min_price, pmax=s.max_price, interval=s.interval, below=s.below_market, silent=s.silent,
             car=W.from_json(s.car_filters), name=f"{s.name} (копия)"[:60], _seen_confirm=True)
    load_filters(d, s)
    profile_junk(d, user, rt)
    d.pop("edit_id", None)
    await cb.answer("Копия: поменяйте что нужно и сохраните")
    await start_wizard(cb.message, state, rt, user, draft=d, step="confirm")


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
            note = f"В выдаче {res.total}, новых {res.new}, прислано {res.sent}"
            if res.skipped:
                note += "\nОтсеяно: " + ", ".join(f"{k} — {v}" for k, v in res.skipped.items())
    else:
        note = f"Ошибка: {res.error}"
    await _render(cb, s.id)
    await cb.message.answer(f"🔄 {escape(s.name)}: {escape(note)}")


@router.callback_query(SearchCB.filter(F.action == "stats"))
async def cb_stats(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    await cb.answer()
    per_day = await repo.new_per_day(s.id, 7)
    top = max(per_day) or 1
    spark = "".join(SPARK[min(len(SPARK) - 1, round(n / top * (len(SPARK) - 1)))] for n in per_day)
    stats = compute_stats([x.price for x in await repo.market_samples(s.id)])
    cheap = await repo.search_items(s.id, limit=5, order="cheap")
    lines = [f"📊 <b>Аналитика</b> · {escape(s.name)}\n",
             f"🆕 Новых за 7 дней: <b>{sum(per_day)}</b>  <code>{spark}</code>",
             f"     сегодня {per_day[-1]}, вчера {per_day[-2]}, в среднем {sum(per_day) / 7:.1f} в день"]
    if stats:
        lines += [f"\n💰 Цены ({stats.count} объявл.):",
                  f"     обычно <b>{money(stats.low)} – {money(stats.high)}</b>",
                  f"     медиана <b>{money(stats.median)}</b>",
                  f"     выгодно — ниже {money(int(stats.median * 0.85))}"]
    else:
        lines.append("\n💰 Для оценки цен нужно хотя бы 8 объявлений с ценой — подождите немного.")
    counts = await repo.skipped_counts(s.id)
    if counts:
        lines.append(f"\n🗑 <b>Отсеяно за 7 дней: {sum(counts.values())}</b>")
        lines += [f"     {escape(k)} — {n}" for k, n in list(counts.items())[:6]]
    if cheap:
        lines.append("\n💎 <b>Самые дешёвые сейчас:</b>")
        for it in cheap:
            mark = ""
            if stats and it.price:
                diff, _ = stats.verdict(it.price)
                mark = f" ({diff:+d}% к медиане)" if diff is not None else ""
            lines.append(f"• <a href=\"{escape(it.url)}\">{escape(it.title[:55])}</a> — {money(it.price)}{mark}")
    lines.append(f"\n🔄 Проверок: {s.checks}, последняя {_ago(s.last_check_at)}")
    await cb.message.answer("\n".join(lines), link_preview_options=NO_PREVIEW)


@router.callback_query(SearchCB.filter(F.action == "last"))
async def cb_last(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    await cb.answer()
    items = await repo.search_items(s.id, limit=15)
    if not items:
        await cb.message.answer("Пока пусто — первая проверка ещё не прошла.")
        return
    lines = [f"📋 <b>Последние объявления</b> · {escape(s.name)}"]
    for it in items:
        mark = "🆕" if it.notified else "•"
        lines.append(f"{mark} <a href=\"{escape(it.url)}\">{escape(it.title[:55])}</a> — {money(it.price)}"
                     + (f" <i>{escape(it.date_text)}</i>" if it.date_text else ""))
    lines.append("\n<i>🆕 — прислано вам как новое; • — было в выдаче при запуске или отсеяно фильтрами.</i>")
    await cb.message.answer("\n".join(lines), link_preview_options=NO_PREVIEW)


@router.callback_query(SearchCB.filter(F.action == "interval"))
async def cb_interval(cb: CallbackQuery, callback_data: SearchCB, user: User, rt: Runtime) -> None:
    s = await _own(cb, user, callback_data.id)
    if s:
        await cb.message.edit_reply_markup(reply_markup=interval_picker(s, rt.min_interval))
        await cb.answer("Как часто проверять?")


@router.callback_query(SearchCB.filter(F.action == "setint"))
async def cb_setint(cb: CallbackQuery, callback_data: SearchCB, user: User, rt: Runtime) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    value = max(callback_data.v, rt.min_interval)
    await repo.update_search(s.id, interval=value)
    await _render(cb, s.id, f"Интервал: {fmt_interval(value)}")


@router.callback_query(SearchCB.filter(F.action == "market"))
async def cb_market(cb: CallbackQuery, callback_data: SearchCB, user: User, monitor: Monitor, settings: Settings) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    idx = MARKET_STEPS.index(s.below_market) if s.below_market in MARKET_STEPS else 0
    value = MARKET_STEPS[(idx + 1) % len(MARKET_STEPS)]
    await repo.update_search(s.id, below_market=value)
    await _render_filters(cb, s.id, user, monitor, settings,
                          f"Присылать только дешевле рынка на {value}%+" if value else "Присылать все новые")


@router.callback_query(SearchCB.filter(F.action == "score"))
async def cb_score(cb: CallbackQuery, callback_data: SearchCB, user: User, monitor: Monitor, settings: Settings) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    value = SCORE_STEPS[(SCORE_STEPS.index(s.min_score) + 1) % len(SCORE_STEPS)] if s.min_score in SCORE_STEPS else 0
    await repo.update_search(s.id, min_score=value)
    await _render_filters(cb, s.id, user, monitor, settings,
                          f"🏅 Присылать только с оценкой от {value} из 100" if value else "🏅 Присылать с любой оценкой")


@router.callback_query(SearchCB.filter(F.action == "exact"))
async def cb_exact(cb: CallbackQuery, callback_data: SearchCB, user: User, monitor: Monitor, settings: Settings) -> None:
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    spec = search_spec(s)
    if not spec.get("query"):
        await cb.answer("Работает для отслеживаний с запросом, созданных в мастере", show_alert=True)
        return
    spec["exact"] = not spec.get("exact")
    await repo.update_search(s.id, spec=json.dumps(spec, ensure_ascii=False))
    await _render_filters(cb, s.id, user, monitor, settings,
                          "📐 Другие версии (Pro, Max, Plus…) не пришлю" if spec["exact"] else "📐 Присылать все версии")


# --------------------------------------------------------------- 🎛 все фильтры на одном экране

async def filters_view(s: Search, user: User, monitor: Monitor, settings: Settings) -> tuple[str, InlineKeyboardMarkup]:
    n_in, n_out = parse_words(s.include_words), parse_words(s.exclude_words)
    common = parse_words(site_prefs(user, s.site or "avito", settings)["stop"])
    junk = junk_label(s, user, settings)
    price = W.price_label(s.min_price, s.max_price)
    spec = search_spec(s)
    exact = bool(spec.get("exact")) if spec.get("query") and spec.get("cat") != "avtomobili" else None
    lines = [f"🎛 <b>Фильтры</b> · {escape(s.name)}\n",
             f"💰 Цена: <b>{price}</b>",
             f"🧹 Фильтр шлака: <b>{junk}</b>",
             "🔥 Цена относительно похожих: <b>" + (f"дешевле на {s.below_market}%+" if s.below_market else "любая") + "</b>",
             "🏅 Оценка объявления: <b>" + (f"от {s.min_score} из 100" if s.min_score else "любая") + "</b>",
             f"✅ Нужные слова: {escape(', '.join(n_in)[:300]) or 'нет'}",
             f"🚫 Стоп-слова: {escape(', '.join(n_out)[:300]) or 'нет'}"
             + (f" + общие: {escape(', '.join(common)[:150])}" if common else "")]
    car = W.from_json(s.car_filters)
    if car:
        lines.append(f"⚙️ Авто: {escape(W.car_label(car))} <i>(меняется в «🧩 Параметры»)</i>")
    total, passed, reasons = await monitor.preview(s, user)
    if total:
        lines.append(f"\n🔬 <b>Проверил на текущей выдаче:</b> из {total} объявлений прошли бы <b>{passed}</b>.")
        if reasons:
            lines.append("Отсев: " + ", ".join(f"{escape(k.removeprefix('🧹 '))} — {n}" for k, n in list(reasons.items())[:7]))
        if total >= 10 and passed <= total * 0.05:
            lines.append("⚠️ Фильтры очень строгие — почти ничего не проходит. Стоит что-то ослабить.")
    lines.append("\n<i>🏅 Оценка 0–100 учитывает цену, состояние, продавца, фото и риски. 65+ — хорошие варианты, "
                 "80+ — только отличные.</i>")
    return "\n".join(lines), filters_kb(s, junk, price, len(n_in), len(n_out), exact)


async def _render_filters(cb: CallbackQuery, search_id: int, user: User, monitor: Monitor, settings: Settings,
                          note: str = "") -> None:
    s = await repo.get_search(search_id)
    if not s:
        await cb.answer()
        return
    text, kb = await filters_view(s, user, monitor, settings)
    try:
        await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass
    await cb.answer(note)


@router.callback_query(SearchCB.filter(F.action == "filters"))
async def cb_filters(cb: CallbackQuery, callback_data: SearchCB, user: User, monitor: Monitor, settings: Settings) -> None:
    if await _own(cb, user, callback_data.id):
        await _render_filters(cb, callback_data.id, user, monitor, settings)


@router.callback_query(SearchCB.filter(F.action == "best"))
async def cb_best(cb: CallbackQuery, callback_data: SearchCB, user: User, monitor: Monitor) -> None:
    """🏆 Не ждать новых: лучшие объявления из тех, что уже висят."""
    s = await _own(cb, user, callback_data.id)
    if not s:
        return
    await cb.answer()
    best = await monitor.best_items(s, user)
    if not best:
        await cb.message.answer(f"🏆 В «{escape(s.name)}» сейчас нет объявлений, которые прошли бы ваши фильтры. "
                                "Посмотрите «🎛 Фильтры» — там видно, что именно их отсеивает.")
        return
    lines = [f"🏆 <b>Лучшее сейчас</b> · {escape(s.name)}\n<i>Из последних объявлений этой выдачи, прошли все фильтры.</i>"]
    kb = InlineKeyboardBuilder()
    for n, (it, listing, v) in enumerate(best, 1):
        rate = market_line(listing, v.market)
        lines.append(f"\n{n}. <b>{v.score.value}/100</b> · <a href=\"{escape(it.url)}\">{escape(it.title[:60])}</a> — "
                     f"<b>{money(it.price)}</b>" + (f"\n   📊 {rate}" if rate else "")
                     + (f"\n   ✅ {escape('; '.join(v.score.plus[:3]))}" if v.score.plus else "")
                     + (f"\n   ⚠️ {escape('; '.join(v.score.minus[:2]))}" if v.score.minus else ""))
        kb.button(text=f"🔍 {n}", callback_data=ItemCB(action="full", pk=it.id))
    kb.adjust(5)
    await cb.message.answer("\n".join(lines), reply_markup=kb.as_markup(), link_preview_options=NO_PREVIEW)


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


WORDS_HELP = ("• <code>скол</code> — вместе с формами: «сколы», «сколов»\n"
              "• <code>\"pro\"</code> в кавычках — ровно это слово\n"
              "• <code>256 + синий</code> — нужны оба сразу\n"
              "• <code>+слово</code> — добавить к списку, <code>-</code> — очистить")
PROMPTS = {
    "price": (EditSearch.price, "💰 Пришлите диапазон цен, например:\n<code>5000-20000</code>, <code>от 5000</code>, "
                                "<code>до 20к</code>, <code>до 1.5м</code>\nЧтобы убрать ограничение — <code>-</code>"),
    "words_in": (EditSearch.words_in, "✅ <b>Нужные слова</b> — через запятую. Пришлю, только если в названии или описании есть "
                                      "<b>хотя бы одно</b>:\n<code>256, 512</code>\n\n" + WORDS_HELP),
    "words_out": (EditSearch.words_out, "🚫 <b>Стоп-слова</b> — через запятую. Такие объявления не придут:\n"
                                        "<code>витрина, скол, восстановленный</code>\n"
                                        "Понимаю отрицания: «без сколов» — придёт, «есть скол» — нет.\n\n" + WORDS_HELP),
    "rename": (EditSearch.rename, "✏️ Пришлите новое название"),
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
    current = {"words_in": s.include_words, "words_out": s.exclude_words}.get(callback_data.action)
    if current:
        text += f"\n\nСейчас: <code>{escape(current[:500])}</code>"
    await cb.message.answer(text, reply_markup=cancel_menu())


async def _finish_edit(message: Message, state: FSMContext, search_id: int, note: str) -> None:
    await state.clear()
    s = await repo.get_search(search_id)
    await message.answer(note, reply_markup=main_menu())
    if s:
        await search_card_message(message, s)


async def _finish_filters(message: Message, state: FSMContext, search_id: int, user: User, monitor: Monitor,
                          settings: Settings, note: str, refresh: bool = False) -> None:
    await state.clear()
    s = await repo.get_search(search_id)
    if s and refresh and s.is_active:         # цена поменяла саму выдачу — сразу запомним новую
        await message.answer(note + "\n⏳ Обновляю выдачу…", reply_markup=main_menu())
        await monitor.check_now(search_id, quiet=True)
        s = await repo.get_search(search_id)
    else:
        await message.answer(note, reply_markup=main_menu())
    if s:
        text, kb = await filters_view(s, user, monitor, settings)
        await message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


def _merge_words(old: str | None, text: str, reset: bool) -> str:
    """«+слово» дополняет список, обычный ввод заменяет его."""
    if reset:
        return ""
    words = parse_words(text.lstrip("+"))
    if text.startswith("+"):
        words = [*parse_words(old), *words]
    out = ""
    for w in dict.fromkeys(words):              # обрезаем по границе слова, а не посередине
        if len(out) + len(w) + 2 > 500:
            break
        out += (", " if out else "") + w
    return out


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
            fields.update(url=url, initialized=False, next_check_at=repo.utcnow() + timedelta(minutes=2))
    await repo.update_search(s.id, **fields)
    return "url" in fields


@router.message(StateFilter(EditSearch), F.text, ~F.text.in_(MENU_BUTTONS))
async def edit_value(message: Message, state: FSMContext, user: User, monitor: Monitor, settings: Settings) -> None:
    data = await state.get_data()
    search_id = data.get("search_id")
    s = await repo.get_search(search_id, user.id) if search_id else None
    if not s:
        await state.clear()
        await message.answer("Отслеживание не найдено.", reply_markup=main_menu())
        return
    current = await state.get_state()
    text = message.text.strip()
    reset = text in {"-", "—", "нет", "сброс"}

    if current == EditSearch.price.state:
        try:
            lo, hi = parse_price_range(text, car=s.site == "drom" or search_is_auto(s))
        except ValueError:
            await message.answer("Не понял диапазон. Пример: <code>5000-20000</code>")
            return
        changed = await apply_price(s, lo, hi)
        await _finish_filters(message, state, s.id, user, monitor, settings, f"💰 Цена: {W.price_label(lo, hi)}", changed)
    elif current == EditSearch.words_in.state:
        await repo.update_search(s.id, include_words=_merge_words(s.include_words, text, reset))
        await _finish_filters(message, state, s.id, user, monitor, settings, "✅ Нужные слова сохранены")
    elif current == EditSearch.words_out.state:
        await repo.update_search(s.id, exclude_words=_merge_words(s.exclude_words, text, reset))
        await _finish_filters(message, state, s.id, user, monitor, settings, "🚫 Стоп-слова сохранены")
    elif current == EditSearch.rename.state:
        await repo.update_search(s.id, name=text[:60] or s.name)
        await _finish_edit(message, state, s.id, "✏️ Название изменено")
