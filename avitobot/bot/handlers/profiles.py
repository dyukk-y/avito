"""Личные настройки для Авито и для Дрома + экран «🧹 Фильтр шлака» (для площадки или отдельного отслеживания)."""
from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ... import prefs as P
from ...analysis import junk as J
from ...avito import urls as av
from ...config import Settings
from ...db import repo
from ...db.models import Search, User
from ...drom import urls as dr
from ...monitor.filters import parse_words
from ..callbacks import JunkCB, SearchCB, SetCB, SiteCB
from ..cards import money
from ..keyboards import MENU_BUTTONS, cancel_menu, fmt_interval, main_menu

router = Router(name="profiles")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
SITE_TITLE = {"avito": "🟢 Авито", "drom": "🚗 Дром"}
INTERVALS = [120, 180, 300, 600, 900, 1800, 3600]


class ProfileForm(StatesGroup):
    city = State()
    stop = State()


def _s(text: str, site: str, a: str, v: str | int = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=SiteCB(site=site, a=a, v=str(v)).pack())


def _j(text: str, sc: str, a: str, k: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=JunkCB(sc=sc, a=a, k=k).pack())


def city_label(site: str, value) -> str:
    if site == "drom":
        if not value:
            return "спрашивать" if value is None else "вся Россия"
        return dr.REGION_BY_CODE.get(int(value), f"регион {value}")
    if not value:
        return "спрашивать"
    return av.city_title(value)


def _cycle(values: list, cur) -> object:
    return values[(values.index(cur) + 1) % len(values)] if cur in values else values[0]


def _age_label(hours: int) -> str:
    return f"{hours // 24} дн" if hours >= 24 and hours % 24 == 0 and hours > 24 else f"{hours} ч"


# --------------------------------------------------------------- профиль площадки

async def profile_view(user: User, site: str, settings: Settings) -> tuple[str, InlineKeyboardMarkup]:
    p = P.site_prefs(user, site, settings)
    rules = set(p["junk"])
    level = J.level_of(site, rules)
    searches = [s for s in await repo.list_searches(user.id) if (s.site or "avito") == site]
    active = sum(1 for s in searches if s.is_active)
    junk_total = sum(s.junk_total or 0 for s in searches)
    lines = [f"{SITE_TITLE[site]} — <b>ваши настройки</b>\n",
             f"🧹 Фильтр шлака: <b>{J.LEVEL_TITLES[level]}</b> ({len(rules)} правил)"
             + (f" · уже отсеял {junk_total}" if junk_total else ""),
             f"📍 {'Регион' if site == 'drom' else 'Город'} для новых отслеживаний: <b>{escape(city_label(site, p['city']))}</b>",
             f"⏱ Интервал для новых: <b>{fmt_interval(int(p['interval']))}</b>",
             f"🕒 Свежесть: присылать объявления не старше <b>{_age_label(int(p['max_age']))}</b>",
             "📉 Снижение цены: " + (f"сообщать от <b>{p['drop']}%</b>" if p["drop"] else "<b>не сообщать</b>"),
             f"🔔 Звук уведомлений: <b>{'выключен' if p['silent'] else 'включён'}</b>",
             f"🚫 Общие стоп-слова: {escape(p['stop'][:200]) if p['stop'] else 'нет'}",
             f"\n🔎 Отслеживаний на {'Дроме' if site == 'drom' else 'Авито'}: {len(searches)}, работают {active}",
             "\n<i>Эти настройки действуют на все отслеживания площадки. У отдельного отслеживания можно задать "
             "свой фильтр шлака в его карточке.</i>"]
    kb = InlineKeyboardBuilder()
    kb.row(_j(f"🧹 Фильтр шлака: {J.LEVEL_TITLES[level]} ›", site, "show"))
    kb.row(_s(f"📍 {'Регион' if site == 'drom' else 'Город'}: {city_label(site, p['city'])} ›", site, "city"))
    kb.row(_s(f"⏱ Интервал: {fmt_interval(int(p['interval']))}", site, "int"),
           _s(f"🕒 Свежесть: {_age_label(int(p['max_age']))}", site, "age"))
    kb.row(_s("📉 Снижение: " + (f"от {p['drop']}%" if p["drop"] else "выкл"), site, "drop"),
           _s("🔕 Без звука" if p["silent"] else "🔔 Со звуком", site, "silent"))
    kb.row(_s("🚫 Общие стоп-слова ›", site, "stop"))
    if searches:
        kb.row(_s("⏸ Пауза всех", site, "pause"), _s("▶️ Запустить все", site, "run"))
    kb.row(_s(f"↔️ {SITE_TITLE['drom' if site == 'avito' else 'avito']}", "drom" if site == "avito" else "avito", "show"),
           InlineKeyboardButton(text="⬅️ Настройки", callback_data=SetCB(action="back").pack()))
    return "\n".join(lines), kb.as_markup()


def city_picker(site: str, current) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if site == "drom":
        buttons = [_s(("✅ " if current == code else "") + name, site, "setcity", code) for name, code in dr.REGIONS[:24]]
        width = 3
        kb_all = _s(("✅ " if current == 0 else "") + "🇷🇺 Вся Россия", site, "setcity", 0)
    else:
        buttons = [_s(("✅ " if current == slug else "") + name, site, "setcity", slug) for name, slug in av.POPULAR_CITIES]
        width = 2
        kb_all = _s(("✅ " if current == av.ALL_RUSSIA else "") + "🇷🇺 Вся Россия", site, "setcity", av.ALL_RUSSIA)
    for i in range(0, len(buttons), width):
        kb.row(*buttons[i:i + width])
    kb.row(kb_all)
    kb.row(_s("✍️ Написать свой", site, "citytext"), _s("❔ Спрашивать каждый раз", site, "setcity", "-"))
    kb.row(_s("⬅️ Назад", site, "show"))
    return kb.as_markup()


async def _edit(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass


async def _save(user: User, site: str, key: str, value) -> User:
    await repo.update_user(user.id, site_prefs=P.with_pref(user, site, key, value))
    fresh = await repo.get_user(user.id)
    assert fresh is not None
    return fresh


@router.callback_query(SiteCB.filter())
async def cb_site(cb: CallbackQuery, callback_data: SiteCB, user: User, settings: Settings, state: FSMContext) -> None:
    site, a, v = callback_data.site, callback_data.a, callback_data.v
    if site not in P.SITES:
        await cb.answer()
        return
    p = P.site_prefs(user, site, settings)
    note = ""
    if a == "city":
        await _edit(cb, f"📍 {'Регион' if site == 'drom' else 'Город'} для новых отслеживаний на "
                        f"{'Дроме' if site == 'drom' else 'Авито'}.\nМастер сразу подставит его — менять не придётся.",
                    city_picker(site, p["city"]))
        await cb.answer()
        return
    if a == "setcity":
        value = None if v == "-" else (int(v) if site == "drom" else v)
        user = await _save(user, site, "city", value)
        note = f"Сохранено: {city_label(site, value)}"
    elif a == "citytext":
        await state.set_state(ProfileForm.city)
        await state.update_data(site=site)
        await cb.answer()
        await cb.message.answer("✍️ Напишите город" + (" (например: Томск)" if site == "drom" else " (например: Тверь)"),
                                reply_markup=cancel_menu())
        return
    elif a == "int":
        user = await _save(user, site, "interval", _cycle([i for i in INTERVALS if i >= settings.MIN_INTERVAL],
                                                          int(p["interval"])))
    elif a == "age":
        user = await _save(user, site, "max_age", _cycle(P.MAX_AGES, int(p["max_age"])))
        note = "Объявления старше — это поднятые/старые, их не пришлю"
    elif a == "drop":
        user = await _save(user, site, "drop", _cycle(P.DROPS, int(p["drop"])))
    elif a == "silent":
        user = await _save(user, site, "silent", not p["silent"])
    elif a == "stop":
        await state.set_state(ProfileForm.stop)
        await state.update_data(site=site)
        await cb.answer()
        await cb.message.answer(f"🚫 Стоп-слова для <b>всех</b> отслеживаний на {'Дроме' if site == 'drom' else 'Авито'}"
                                " — через запятую.\nНапример: <code>витрина, реплика, восстановленный</code>\n"
                                "Сбросить — <code>-</code>", reply_markup=cancel_menu())
        return
    elif a in {"pause", "run"}:
        n = await repo.set_site_active(user.id, site, a == "run")
        note = (f"▶️ Запущено: {n}" if a == "run" else f"⏸ На паузе: {n}")
    text, kb = await profile_view(user, site, settings)
    await _edit(cb, text, kb)
    await cb.answer(note)


@router.message(ProfileForm.city, F.text, ~F.text.in_(MENU_BUTTONS))
async def set_city_text(message: Message, state: FSMContext, user: User, settings: Settings) -> None:
    site = (await state.get_data()).get("site", "avito")
    text = message.text.strip()
    if site == "drom":
        code = next((c for name, c in dr.REGIONS if name.lower().startswith(text.lower()[:5])), None)
        if code is None:
            await message.answer("Не нашёл такой регион в списке Дрома. Выберите кнопкой или напишите крупный город рядом.")
            return
        value = code
    else:
        value = av.city_slug(text)
    await state.clear()
    user = await _save(user, site, "city", value)
    await message.answer(f"📍 Сохранено: {escape(city_label(site, value))}", reply_markup=main_menu())
    view, kb = await profile_view(user, site, settings)
    await message.answer(view, reply_markup=kb)


@router.message(ProfileForm.stop, F.text, ~F.text.in_(MENU_BUTTONS))
async def set_stop_text(message: Message, state: FSMContext, user: User, settings: Settings) -> None:
    site = (await state.get_data()).get("site", "avito")
    text = message.text.strip()
    words = "" if text in {"-", "—", "нет"} else ", ".join(parse_words(text))[:500]
    await state.clear()
    user = await _save(user, site, "stop", words)
    await message.answer("🚫 Стоп-слова сохранены" if words else "🚫 Стоп-слова убраны", reply_markup=main_menu())
    view, kb = await profile_view(user, site, settings)
    await message.answer(view, reply_markup=kb)


# --------------------------------------------------------------- фильтр шлака

def junk_view(site: str, rules: set[str], scope: str, title: str, inherited: bool | None = None,
              auto: bool = True, counts: dict[str, int] | None = None) -> tuple[str, InlineKeyboardMarkup]:
    level = J.level_of(site, rules)
    available = J.rules_for(site, auto=auto)
    lines = [f"🧹 <b>Фильтр шлака</b> · {escape(title)}",
             f"Уровень: <b>{J.LEVEL_TITLES[level]}</b>" + (" (как в профиле площадки)" if inherited else ""), ""]
    for r in available:
        mark = "✅" if r.key in rules else "▫️"
        lines.append(f"{mark} <b>{r.label}</b> — {r.hint}")
    if site == "avito" and auto:
        lines.append("\n<i>Автомобильные правила (🏢📄💥🚢↩️) работают только в поисках машин и мототехники.</i>")
    if counts:
        lines.append("\n📊 <b>Отсеяно за 7 дней</b>: " + ", ".join(f"{escape(k.removeprefix('🧹 '))} — {n}"
                                                                 for k, n in list(counts.items())[:8]))
    lines.append("\n<i>Базовый — только явный мусор. Строгий — ещё магазины/салоны, «не по запросу», подозрительно "
                 "дешёвые, битые и «под заказ». Всё отсеянное можно посмотреть — ничего не пропадает молча.</i>")
    kb = InlineKeyboardBuilder()
    kb.row(*[_j(("✅ " if level == lv else "") + J.LEVEL_TITLES[lv].capitalize(), scope, "lvl", lv) for lv in J.LEVELS])
    buttons = [_j(("✅ " if r.key in rules else "▫️ ") + r.label, scope, "t", r.key) for r in available]
    for i in range(0, len(buttons), 2):
        kb.row(*buttons[i:i + 2])
    if scope.startswith("s"):
        sid = int(scope[1:])
        if not inherited:
            kb.row(_j("↩️ Как в профиле площадки", scope, "inherit"))
        kb.row(InlineKeyboardButton(text="🗑 Что отсеяно", callback_data=SearchCB(action="skipped", id=sid).pack()),
               InlineKeyboardButton(text="⬅️ К отслеживанию", callback_data=SearchCB(action="open", id=sid).pack()))
    else:
        kb.row(_s("⬅️ Назад", site, "show"))
    return "\n".join(lines), kb.as_markup()


async def search_junk_view(s: Search, user: User, settings: Settings) -> tuple[str, InlineKeyboardMarkup]:
    own = P.parse_rules(s.junk)
    rules = own if own is not None else set(P.site_prefs(user, s.site or "avito", settings)["junk"])
    return junk_view(s.site or "avito", rules, f"s{s.id}", s.name, inherited=own is None,
                     auto=P.search_is_auto(s), counts=await repo.skipped_counts(s.id))


@router.callback_query(JunkCB.filter())
async def cb_junk(cb: CallbackQuery, callback_data: JunkCB, user: User, settings: Settings) -> None:
    sc, a, k = callback_data.sc, callback_data.a, callback_data.k
    note = ""
    if sc in P.SITES:
        rules = set(P.site_prefs(user, sc, settings)["junk"])
        if a == "lvl" and k in J.LEVELS:
            rules = J.preset(sc, k)
            note = f"Фильтр: {J.LEVEL_TITLES[k]}"
        elif a == "t" and k in J.RULES:
            rules ^= {k}
        if a in {"lvl", "t"}:
            user = await _save(user, sc, "junk", sorted(rules))
        text, kb = junk_view(sc, rules, sc, f"{SITE_TITLE[sc]} — все отслеживания")
        await _edit(cb, text, kb)
        await cb.answer(note)
        return

    if not sc.startswith("s") or not sc[1:].isdigit():
        await cb.answer()
        return
    s = await repo.get_search(int(sc[1:]), user.id)
    if not s:
        await cb.answer("Отслеживание не найдено", show_alert=True)
        return
    site = s.site or "avito"
    own = P.parse_rules(s.junk)
    current = own if own is not None else set(P.site_prefs(user, site, settings)["junk"])
    if a == "lvl" and k in J.LEVELS:
        await repo.update_search(s.id, junk=P.dump_rules(J.preset(site, k)))
        note = f"Для этого отслеживания: {J.LEVEL_TITLES[k]}"
    elif a == "t" and k in J.RULES:
        await repo.update_search(s.id, junk=P.dump_rules(current ^ {k}))
    elif a == "inherit":
        await repo.update_search(s.id, junk="")
        note = "Теперь как в профиле площадки"
    s = await repo.get_search(s.id)
    assert s is not None
    text, kb = await search_junk_view(s, user, settings)
    await _edit(cb, text, kb)
    await cb.answer(note)


@router.callback_query(SearchCB.filter(F.action == "skipped"))
async def cb_skipped(cb: CallbackQuery, callback_data: SearchCB, user: User) -> None:
    s = await repo.get_search(callback_data.id, user.id)
    if not s:
        await cb.answer("Отслеживание не найдено", show_alert=True)
        return
    await cb.answer()
    items = await repo.skipped_items(s.id, limit=20)
    if not items:
        await cb.message.answer(f"🗑 В «{escape(s.name)}» пока ничего не отсеяно.")
        return
    lines = [f"🗑 <b>Что отсеяно</b> · {escape(s.name)}\n<i>Последние 20 — с причиной. Если фильтр ошибается, "
             "выключите правило в «🧹 Фильтр шлака».</i>\n"]
    for it in items:
        lines.append(f"• <a href=\"{escape(it.url)}\">{escape(it.title[:50])}</a> — {money(it.price)}\n"
                     f"   <i>{escape(it.skip_reason)}</i>")
    await cb.message.answer("\n".join(lines)[:4000], link_preview_options=NO_PREVIEW)
