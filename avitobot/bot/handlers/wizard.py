"""Мастер «➕ Новое отслеживание»: всё настраивается кнопками, без копирования ссылок.

Мастер живёт в одном сообщении, которое обновляется на каждом шаге. Текст, присланный во время мастера,
понимается по текущему шагу (запрос, город, цена, марка, модель, годы, название).
"""
from __future__ import annotations

import logging
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ... import prefs as P
from ... import sites
from ...analysis import junk as J
from ...analysis.cars import DRIVE, FUEL, GEARBOX
from ...analysis.price import compute_stats
from ...avito import urls as av
from ...db import repo
from ...db.models import Search, User
from ...drom import urls as dr
from ...monitor.filters import parse_price_range
from ...monitor.service import Monitor
from ...runtime import Runtime
from .. import wizard_logic as W
from ..cards import money
from ..keyboards import BTN_NEW, MENU_BUTTONS, main_menu

log = logging.getLogger(__name__)
router = Router(name="wizard")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


class Wiz(StatesGroup):
    active = State()


class WZ(CallbackData, prefix="wz"):
    a: str
    v: str = ""


def _b(text: str, a: str, v: str | int = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=WZ(a=a, v=str(v)).pack())


def _nav(d: dict, step: str, skip: str | None = None) -> list[InlineKeyboardButton]:
    row = []
    if W.prev_step(d, step):
        row.append(_b("⬅️ Назад", "back"))
    if skip:
        row.append(_b(skip, "next"))
    row.append(_b("✖️ Отмена", "cancel"))
    return row


# ------------------------------------------------------------------ экраны

def render(d: dict, step: str, rt: Runtime) -> tuple[str, InlineKeyboardMarkup]:
    seq = W.steps(d)
    num = f"Шаг {seq.index(step) + 1} из {len(seq)} · " if step in seq and step != "confirm" else ""
    head = "✏️ <b>Изменение отслеживания</b>" if d.get("edit_id") else "➕ <b>Новое отслеживание</b>"
    summary = W.summary(d, with_url=step == "confirm")
    text = f"{head}\n{num}<b>{W.STEP_TITLES[step]}</b>\n" + (f"\n{summary}\n" if summary else "")
    kb = InlineKeyboardBuilder()

    if step == "site":
        text += "\nГде будем искать?"
        kb.row(_b("🟢 Авито — всё что угодно", "site", "avito"))
        kb.row(_b("🚗 Дром — автомобили", "site", "drom"))
        kb.row(_b("🔗 У меня есть готовая ссылка", "site", "link"))
        kb.row(_b("✖️ Отмена", "cancel"))

    elif step == "cat":
        text += "\nВыберите категорию 👇"
        buttons = [_b(("✅ " if d.get("cat") == slug else "") + name, "cat", i) for i, (name, slug) in enumerate(av.CATEGORIES)]
        for i in range(0, len(buttons), 2):
            kb.row(*buttons[i:i + 2])
        kb.row(*_nav(d, step))

    elif step == "query":
        text += ("\n✍️ <b>Напишите, что ищете</b> — как в поиске Авито.\n"
                 "Например: <code>iphone 13 pro</code>, <code>диван угловой</code>, <code>ps5</code>")
        if d.get("cat"):
            kb.row(_b("📂 Без запроса — вся категория", "noq"))
        kb.row(_b("🔤 Искать только в названиях: " + ("да" if d.get("title_only") else "нет"), "tog", "title_only"))
        kb.row(*_nav(d, step, "Далее ➡️" if d.get("query") else None))

    elif step == "city":
        text += "\nГде искать? Выберите город или <b>напишите название</b> своего 👇"
        if d.get("site") == "drom":
            buttons = [_b(("✅ " if d.get("region") == code else "") + name, "region", code) for name, code in dr.REGIONS[:24]]
            for i in range(0, len(buttons), 3):
                kb.row(*buttons[i:i + 3])
            kb.row(_b("🇷🇺 Вся Россия", "region", 0))
        else:
            buttons = [_b(("✅ " if d.get("city") == slug else "") + name, "city", slug) for name, slug in av.POPULAR_CITIES]
            for i in range(0, len(buttons), 2):
                kb.row(*buttons[i:i + 2])
            kb.row(_b("🇷🇺 Вся Россия", "city", av.ALL_RUSSIA))
        chosen = ("region" in d) if d.get("site") == "drom" else ("city" in d)
        if chosen and d.get("_city_from_profile"):
            text += "\n<i>📍 Подставил из ваших настроек — можно сразу «Далее».</i>"
        kb.row(*_nav(d, step, "Далее ➡️" if chosen else None))

    elif step == "price":
        text += "\nДо какой цены? Или <b>напишите диапазон</b>: <code>10000-50000</code>, <code>от 20к</code>, <code>до 1.5м</code>"
        presets = W.DROM_PRICES if d.get("site") == "drom" else W.AVITO_PRICES
        buttons = [_b(("✅ " if d.get("pmax") == p and not d.get("pmin") else "") + f"до {W.short_money(p)}", "price", p)
                   for p in presets]
        for i in range(0, len(buttons), 4):
            kb.row(*buttons[i:i + 4])
        kb.row(_b("💰 Любая цена", "price", 0))
        kb.row(*_nav(d, step, "Далее ➡️" if ("pmin" in d or "pmax" in d) else None))

    elif step == "extras":
        text += "\nДополнительно (можно ничего не менять) 👇"
        if d.get("site") != "drom" and not d.get("manual_url"):
            kb.row(_b(("✅ " if d.get("delivery") else "▫️ ") + "🚚 Только с Авито Доставкой", "tog", "delivery"))
            kb.row(_b(("✅ " if d.get("private") else "▫️ ") + "👤 Только частные продавцы", "tog", "private"))
        for key, (label, _) in W.STOP_PRESETS.items():
            on = key in d.get("stop", [])
            kb.row(_b(("✅ " if on else "▫️ ") + label.replace("🚫 ", ""), "stop", key))
        below = d.get("below", 0)
        kb.row(_b(f"🔥 Только дешевле рынка: {'на ' + str(below) + '%+' if below else 'выкл'}", "below"))
        text += "\n\n<i>🔥 — бот сравнивает цену с медианой по этому поиску и присылает только выгодные.</i>"
        kb.row(*_nav(d, step, "Далее ➡️"))

    elif step == "brand":
        text += "\nКакая марка? Выберите или <b>напишите</b> (можно по-русски: «тойота») 👇"
        buttons = [_b(("✅ " if d.get("brand") == slug else "") + name, "brand", i) for i, (name, slug) in enumerate(dr.BRANDS)]
        for i in range(0, len(buttons), 3):
            kb.row(*buttons[i:i + 3])
        kb.row(_b("🚘 Любая марка", "brand", "any"))
        kb.row(*_nav(d, step))

    elif step == "model":
        text += ("\n✍️ <b>Напишите модель</b>, например <code>camry</code>, <code>rav4</code>, <code>vesta</code>, "
                 "<code>land cruiser prado</code> — или выберите «Любая».")
        kb.row(_b("🚘 Любая модель", "model", "any"))
        kb.row(*_nav(d, step))

    elif step == "year":
        car = d.get("car", {})
        text += "\nГод выпуска — <b>от</b>. Или напишите диапазон: <code>2012-2018</code>"
        buttons = [_b(("✅ " if car.get("year_min") == y else "") + f"от {y}", "year", y) for y in W.YEARS]
        for i in range(0, len(buttons), 4):
            kb.row(*buttons[i:i + 4])
        kb.row(_b("📅 Любой год", "year", 0))
        kb.row(*_nav(d, step, "Далее ➡️" if car.get("year_min") or car.get("year_max") else None))

    elif step == "car":
        car = d.get("car", {})
        text += "\nОтметьте, что подходит (ничего не отмечено — подходит всё) 👇"
        for key, table, title in (("gearbox", GEARBOX, "Коробка"), ("fuel", FUEL, "Топливо"), ("drive", DRIVE, "Привод")):
            kb.row(InlineKeyboardButton(text=f"— {title} —", callback_data=WZ(a="noop").pack()))
            row = [_b(("✅ " if k in car.get(key, []) else "") + label, "car", f"{key}.{k}") for k, (label, _) in table.items()]
            for i in range(0, len(row), 3):
                kb.row(*row[i:i + 3])
        km = car.get("mileage_max") or 0
        kb.row(_b(f"🛣 Пробег: {'до ' + W.short_money(km) + ' км' if km else 'любой'}", "km"))
        kb.row(_b(("✅ " if car.get("no_damaged") else "▫️ ") + "Без битых и «не на ходу»", "car", "no_damaged.1"))
        if d.get("site") == "drom" or d.get("manual_url"):
            for key, (label, _) in list(W.STOP_PRESETS.items())[2:3]:
                kb.row(_b(("✅ " if key in d.get("stop", []) else "▫️ ") + label.replace("🚫 ", "") + " (перекупы)", "stop", key))
        kb.row(*_nav(d, step, "Далее ➡️"))

    elif step == "confirm":
        d["_seen_confirm"] = True
        text = (f"{head}\n<b>Всё готово — проверьте</b>\n\n{W.summary(d, with_url=False)}\n"
                f"🧹 Фильтр шлака: <b>{junk_draft_label(d)}</b>\n"
                f"🏷 Название: <b>{escape(W.default_name(d))}</b>\n\n🔗 <code>{escape(W.build_url(d))}</code>\n\n"
                "<i>Можно написать сообщением своё название. 🧹 — что не присылать: перекупов, «куплю», "
                "аксессуары, битые, мошенников…</i>")
        seq = [s for s in W.steps(d) if s not in {"site", "confirm"}]
        edit = [_b(f"✏️ {W.STEP_TITLES[s]}", "go", s) for s in seq]
        for i in range(0, len(edit), 3):
            kb.row(*edit[i:i + 3])
        ints = [_b(("✅ " if d.get("interval") == sec else "") + W.interval_label(sec), "int", sec)
                for sec in W.INTERVALS if sec >= rt.min_interval]
        kb.row(InlineKeyboardButton(text="— Как часто проверять —", callback_data=WZ(a="noop").pack()))
        for i in range(0, len(ints), 4):
            kb.row(*ints[i:i + 4])
        kb.row(_b("🔕 Без звука" if d.get("silent") else "🔔 Со звуком", "silent"),
               _b("🧹 Шлак: " + junk_draft_label(d), "junk"))
        kb.row(_b("💾 Сохранить" if d.get("edit_id") else "✅ Создать и запустить", "save"))
        kb.row(_b("✖️ Отмена", "cancel"))
    return text, kb.as_markup()


JUNK_CYCLE = ["", "off", "base", "strict"]


def junk_draft_label(d: dict) -> str:
    lvl = d.get("junk") or ""
    if not lvl:
        return f"как в профиле ({d.get('_junk_profile', 'строгий')})"
    return J.LEVEL_TITLES.get(lvl, lvl)


def _profile_junk(d: dict, user: User, rt: Runtime) -> None:
    site = d.get("site") or "avito"
    rules = set(P.site_prefs(user, site, rt.settings)["junk"])
    d["_junk_profile"] = J.LEVEL_TITLES[J.level_of(site, rules)]


async def _show(target: Message | CallbackQuery, state: FSMContext, rt: Runtime, step: str | None = None) -> None:
    data = await state.get_data()
    d = data.get("draft", {})
    step = step or data.get("step", "site")
    await state.update_data(step=step, draft=d)
    text, kb = render(d, step, rt)
    msg = target.message if isinstance(target, CallbackQuery) else None
    msg_id = data.get("msg_id")
    bot = target.bot
    chat_id = (msg or target).chat.id
    if msg_id:
        try:
            await bot.edit_message_text(text=text, chat_id=chat_id, message_id=msg_id, reply_markup=kb,
                                        link_preview_options=NO_PREVIEW)
            return
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                return
    sent = await bot.send_message(chat_id, text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    await state.update_data(msg_id=sent.message_id)


async def start_wizard(message: Message, state: FSMContext, rt: Runtime, user: User, draft: dict | None = None,
                       step: str = "site") -> None:
    if draft is None and await repo.count_searches(user.id) >= rt.max_searches and not rt.is_admin(user.id):
        await message.answer(f"Достигнут лимит: {rt.max_searches} отслеживаний. Удалите ненужное в «🔎 Мои отслеживания».")
        return
    await state.set_state(Wiz.active)
    await state.set_data({"draft": draft or W.new_draft(max(300, rt.min_interval)), "step": step})
    await _show(message, state, rt)


@router.message(Command("new"))
@router.message(F.text == BTN_NEW)
async def cmd_new(message: Message, state: FSMContext, rt: Runtime, user: User) -> None:
    await start_wizard(message, state, rt, user)


async def edit_search_wizard(message: Message, state: FSMContext, rt: Runtime, user: User, search: Search) -> None:
    d = W.from_json(search.spec)
    if not d:  # поиск по вставленной ссылке
        d = {"site": search.site or "avito", "manual_url": search.url, "pmin": search.min_price,
             "pmax": search.max_price, "stop": [], "car": W.from_json(search.car_filters)}
    d.update(edit_id=search.id, interval=search.interval, silent=search.silent, below=search.below_market,
             name=search.name, _seen_confirm=True)
    own = P.parse_rules(search.junk)
    d.pop("junk", None)
    d.pop("junk_rules", None)
    if own is not None:
        d["junk"] = J.level_of(search.site or "avito", own)
        if d["junk"] == "custom":
            d["junk_rules"] = sorted(own)
    _profile_junk(d, user, rt)
    d.setdefault("car", W.from_json(search.car_filters))
    await start_wizard(message, state, rt, user, draft=d, step="confirm")


# ------------------------------------------------------------------ кнопки

@router.callback_query(WZ.filter(F.a == "noop"))
async def cb_noop(cb: CallbackQuery) -> None:
    await cb.answer()


@router.callback_query(WZ.filter())
async def cb_wizard(cb: CallbackQuery, callback_data: WZ, state: FSMContext, rt: Runtime, user: User,
                    monitor: Monitor) -> None:
    data = await state.get_data()
    if "draft" not in data:
        await cb.answer("Мастер устарел — начните заново: ➕ Новый поиск", show_alert=True)
        return
    await state.update_data(msg_id=cb.message.message_id)
    d: dict = data["draft"]
    step: str = data.get("step", "site")
    a, v = callback_data.a, callback_data.v
    goto: str | None = None

    if a == "cancel":
        await state.clear()
        await cb.message.edit_text("Создание отменено." if not d.get("edit_id") else "Изменения отменены.")
        await cb.answer()
        return
    if a == "back":
        goto = W.prev_step(d, step) or step
    elif a == "next":
        goto = W.next_step(d, step)
    elif a == "go":
        goto = v
    elif a == "site":
        if v == "link":
            await state.clear()
            await cb.message.edit_text("🔗 Пришлите ссылку на выдачу Авито или Дрома — я добавлю её как отслеживание.\n"
                                       "<i>Например: https://www.avito.ru/moskva/telefony?q=iphone</i>")
            await cb.answer()
            return
        p = P.site_prefs(user, v, rt.settings)
        d = {**W.new_draft(max(int(p["interval"]), rt.min_interval)), "site": v, "silent": bool(p["silent"])}
        if p["city"] is not None:
            if v == "drom":
                d["region"] = int(p["city"]) or None
            else:
                d["city"] = p["city"]
            d["_city_from_profile"] = True
        _profile_junk(d, user, rt)
        goto = W.next_step(d, "site")
    elif a == "cat":
        name, slug = av.CATEGORIES[int(v)]
        d["cat"] = slug
        goto = "query"
    elif a == "noq":
        d["query"] = ""
        d["title_only"] = False
        goto = W.next_step(d, "query")
    elif a == "tog":
        d[v] = not d.get(v)
        goto = step
    elif a == "city":
        d["city"] = v
        goto = W.next_step(d, "city")
    elif a == "region":
        d["region"] = int(v) or None
        goto = W.next_step(d, "city")
    elif a == "price":
        d["pmin"], d["pmax"] = None, int(v) or None
        goto = W.next_step(d, "price")
    elif a == "stop":
        stop = set(d.get("stop", []))
        stop ^= {v}
        d["stop"] = [k for k in W.STOP_PRESETS if k in stop]
        goto = step
    elif a == "below":
        steps_ = [0, 10, 20, 30]
        d["below"] = steps_[(steps_.index(d.get("below", 0)) + 1) % len(steps_)] if d.get("below", 0) in steps_ else 0
        goto = step
    elif a == "brand":
        if v == "any":
            d["brand"], d["brand_name"], d["model"], d["model_name"] = "", "", "", ""
            goto = "city"
        else:
            name, slug = dr.BRANDS[int(v)]
            d["brand"], d["brand_name"] = slug, name
            goto = "model"
    elif a == "model":
        d["model"], d["model_name"] = "", ""
        goto = "city"
    elif a == "year":
        car = d.setdefault("car", {})
        car["year_min"], car["year_max"] = (int(v) or None), None
        goto = W.next_step(d, "year")
    elif a == "car":
        car = d.setdefault("car", {})
        key, val = v.split(".", 1)
        if key == "no_damaged":
            car["no_damaged"] = not car.get("no_damaged")
        else:
            cur = set(car.get(key, []))
            cur ^= {val}
            car[key] = sorted(cur)
        goto = step
    elif a == "km":
        car = d.setdefault("car", {})
        cur = car.get("mileage_max") or 0
        car["mileage_max"] = W.MILEAGES[(W.MILEAGES.index(cur) + 1) % len(W.MILEAGES)] if cur in W.MILEAGES else 0
        goto = step
    elif a == "int":
        d["interval"] = max(int(v), rt.min_interval)
        goto = "confirm"
    elif a == "silent":
        d["silent"] = not d.get("silent")
        goto = "confirm"
    elif a == "junk":
        cur = d.get("junk") or ""
        d["junk"] = JUNK_CYCLE[(JUNK_CYCLE.index(cur) + 1) % len(JUNK_CYCLE)] if cur in JUNK_CYCLE else ""
        d.pop("junk_rules", None)
        goto = "confirm"
    elif a == "save":
        await cb.answer("⏳ Сохраняю и проверяю…")
        await _save(cb.message, state, d, user, rt, monitor)
        return

    await state.update_data(draft=d)
    await cb.answer()
    await _show(cb, state, rt, goto or step)


# ------------------------------------------------------------------ текст во время мастера

@router.message(Wiz.active, F.text, ~F.text.in_(MENU_BUTTONS), ~F.text.startswith("/"))
async def wizard_text(message: Message, state: FSMContext, rt: Runtime, user: User) -> None:
    data = await state.get_data()
    d: dict = data.get("draft", {})
    step: str = data.get("step", "site")
    text = message.text.strip()
    error = ""
    goto = step

    if step in {"site", "query", "cat"} and sites.find_url(text):
        await state.clear()
        await message.answer("Похоже на ссылку — добавляю её как отслеживание 👇")
        from .searches import add_search
        await add_search(message, user, sites.find_url(text), rt)
        return
    if step in {"query", "cat"} and d.get("site") == "avito":
        d["query"] = text[:100]
        goto = W.next_step(d, "query")
    elif step == "city":
        if d.get("site") == "drom":
            match = next((code for name, code in dr.REGIONS if name.lower().startswith(text.lower()[:5])), None)
            if match:
                d["region"] = match
                goto = W.next_step(d, "city")
            else:
                error = "Не нашёл такой регион в списке Дрома — выберите кнопкой или «Вся Россия»."
        else:
            d["city"] = av.city_slug(text)
            goto = W.next_step(d, "city")
    elif step == "price":
        try:
            d["pmin"], d["pmax"] = parse_price_range(text)
            goto = W.next_step(d, "price")
        except ValueError:
            error = "Не понял цену. Пример: <code>10000-50000</code> или <code>до 30к</code>"
    elif step == "brand":
        d["brand"] = dr.find_brand(text)
        d["brand_name"] = dr.BRAND_BY_SLUG.get(d["brand"], text.strip().title())
        goto = "model"
    elif step == "model":
        d["model"] = dr.slugify(text)
        d["model_name"] = text.strip().title()[:40]
        goto = "city"
    elif step == "year":
        try:
            ymin, ymax = W.parse_year_range(text)
            car = d.setdefault("car", {})
            car["year_min"], car["year_max"] = ymin, ymax
            goto = W.next_step(d, "year")
        except ValueError:
            error = "Не понял годы. Пример: <code>2012-2018</code> или <code>от 2015</code>"
    elif step == "confirm":
        d["name"] = text[:60]
    else:
        error = "На этом шаге нужно выбрать вариант кнопкой 👆"

    try:
        await message.delete()  # чтобы чат оставался чистым — всё в одном сообщении мастера
    except TelegramBadRequest:
        pass
    await state.update_data(draft=d)
    if error:
        await message.answer(error)
    await _show(message, state, rt, goto)


# ------------------------------------------------------------------ сохранение

async def _save(message: Message, state: FSMContext, d: dict, user: User, rt: Runtime, monitor: Monitor) -> None:
    from .searches import search_card_message

    url = W.build_url(d)
    fields = dict(min_price=d.get("pmin"), max_price=d.get("pmax"), exclude_words=W.exclude_words(d),
                  below_market=d.get("below", 0), silent=bool(d.get("silent")),
                  car_filters=W.to_json(W.car_filters(d)) if W.car_filters(d) else "")
    lvl = d.get("junk") or ""
    site = d.get("site") or "avito"
    if lvl in J.LEVELS:
        fields["junk"] = P.dump_rules(J.preset(site, lvl))
    elif lvl == "custom":
        fields["junk"] = P.dump_rules(set(d.get("junk_rules") or []))
    else:
        fields["junk"] = ""
    spec = "" if d.get("manual_url") else W.to_json({k: v for k, v in d.items() if k not in {"junk", "junk_rules"}})
    name = W.default_name(d)
    edit_id = d.get("edit_id")
    await state.clear()

    if edit_id:
        old = await repo.get_search(edit_id, user.id)
        if not old:
            await message.edit_text("Поиск не найден.")
            return
        changed_url = old.url != url
        await repo.update_search(edit_id, url=url, name=name, spec=spec, interval=d.get("interval", old.interval),
                                 **fields, **({"initialized": False, "next_check_at": repo.utcnow()} if changed_url else {}))
        await message.edit_text("💾 Сохранено." + (" Выдача изменилась — первая проверка запомнит её заново, "
                                                   "без лишних уведомлений." if changed_url else ""))
        search = await repo.get_search(edit_id)
        await search_card_message(message, search)
        return

    search = await repo.create_search(user.id, name, url, d.get("interval", 300), site=d.get("site", "avito"),
                                      spec=spec, **fields)
    await message.edit_text(f"✅ Отслеживание «{escape(name)}» создано.\n⏳ Проверяю выдачу…")
    res = await monitor.check_now(search.id, quiet=True)

    # Дром: если такой модели нет в адресах, ищем по марке и фильтруем по названию
    if not res.ok and d.get("site") == "drom" and d.get("model") and "404" in res.error:
        d2 = {**d, "model": ""}
        await repo.update_search(search.id, url=W.build_url(d2), is_active=True, error_streak=0, last_error="",
                                 include_words=d.get("model_name", "").lower(), spec=W.to_json(d2))
        res = await monitor.check_now(search.id, quiet=True)

    search = await repo.get_search(search.id)
    junk = P.junk_label(search, user, rt.settings)
    text = await first_result_text(search, res.ok, res.error, res.total, junk)
    if res.notes:
        text += "\n\n" + "\n".join(escape(n) for n in res.notes)
    await message.answer(text, reply_markup=main_menu(), link_preview_options=NO_PREVIEW)
    await search_card_message(message, search)


async def first_result_text(search: Search, ok: bool, error: str, total: int, junk: str = "") -> str:
    if not ok:
        text = f"⚠️ Первая проверка не удалась: {escape(error)}\n"
        if "404" in error or "не найдена" in error:
            text += "Похоже, такой страницы нет — проверьте город/модель через «🧩 Параметры»."
        else:
            text += ("Бот продолжит попытки сам. Если сайт ограничивает доступ — владелец может добавить прокси: "
                     "⚙️ Настройки → 🛠 Администрирование → 🌐 Прокси.")
        return text
    lines = [f"🎯 <b>{escape(search.name)}</b> запущен!",
             f"Сейчас в выдаче <b>{total}</b> объявлений — я их запомнил и пришлю только <b>новые</b>."]
    if total == 0:
        lines.append("Пока пусто — возможно, условия слишком строгие. Новые объявления всё равно придут.")
    items = await repo.search_items(search.id, limit=40)
    stats = compute_stats([i.price for i in items if i.price])
    if stats:
        lines.append(f"📊 Цены сейчас: обычно {money(stats.low)} – {money(stats.high)}, медиана {money(stats.median)}")
    if junk and not junk.startswith("выключен"):
        lines.append(f"🧹 Фильтр шлака: {junk} — перекупов, «куплю», аксессуары вместо товара, перевыложенные "
                     "и мошеннические объявления не пришлю. Что отсеяно — в карточке отслеживания.")
    fresh = items[:3]
    if fresh:
        lines.append("\n🕒 Самые свежие сейчас:")
        for it in fresh:
            lines.append(f"• <a href=\"{escape(it.url)}\">{escape(it.title[:60])}</a> — {money(it.price)}")
    return "\n".join(lines)
