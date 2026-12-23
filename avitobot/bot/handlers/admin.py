"""🛠 Администрирование — вся настройка бота кнопками: доступ, приглашения, пользователи, прокси, лимиты, рассылка."""
from __future__ import annotations

import asyncio
import logging
import tempfile
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ... import doctor
from ...db import repo
from ...db.session import backup as backup_db
from ...monitor.service import Monitor
from ...runtime import Runtime, parse_proxy_lines
from ...vault import BadBackup, Vault
from ..callbacks import AdmCB, AdminCB
from ..cards import fit
from ..keyboards import MENU_BUTTONS, cancel_menu, fmt_interval, main_menu

log = logging.getLogger(__name__)
router = Router(name="admin")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
MIN_INTERVALS = [60, 120, 180, 300, 600]
MAX_SEARCHES = [3, 5, 10, 20, 50]
MODES = ["auto", "http", "browser"]
BACKUP_FILES = (".sqlite3", ".sqlite3.gz", ".sqlite", ".db", ".db.gz")
MODE_TITLES = {"auto": "авто (быстро, при блокировке — браузер)", "http": "только быстрые запросы",
               "browser": "только браузер Chromium"}


class AdminForm(StatesGroup):
    proxies = State()
    broadcast = State()


def button(text: str, action: str, v: str | int = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=AdmCB(action=action, v=str(v)).pack())


_b = button


async def home_view(rt: Runtime, monitor: Monitor) -> tuple[str, InlineKeyboardMarkup]:
    g = await repo.search_stats()
    f = monitor.fetcher
    lines = ["🛠 <b>Администрирование</b>\n",
             f"👑 Владелец: <code>{rt.owner_id or '—'}</code> · админов: {len(rt.admins)}",
             f"🔒 Бот закрытый: только приглашённые · активных приглашений {len(rt.active_invites())}"
             + (f" · отклонено {len(rt.banned)}" if rt.banned else ""),
             f"👥 Пользователей: {g['users']} · отслеживаний: {g['active']} из {g['searches']} работают",
             f"🌐 Прокси: {len(rt.proxies) or 'нет (прямое соединение)'}",
             f"⚙️ Загрузка: {MODE_TITLES.get(rt.fetch_mode, rt.fetch_mode)}",
             f"⏱ Мин. интервал: {fmt_interval(rt.min_interval)} · 🔢 лимит отслеживаний: {rt.max_searches}",
             f"\n📡 Запросов: {f.stats['requests']} · успешно {f.stats['ok']} · блокировок {f.stats['blocked']} · "
             f"ошибок {f.stats['errors']} · отправлено карточек {monitor.total_sent}"]
    if f.last_error:
        lines.append(f"⚠️ Последняя ошибка: {escape(f.last_error[:160])}")
    kb = InlineKeyboardBuilder()
    kb.row(_b("🎟 Пригласить человека", "inv"), _b("👥 Пользователи", "users"))
    kb.row(_b(f"🌐 Прокси ({len(rt.proxies)})", "px"), _b(f"⚙️ Загрузка: {rt.fetch_mode}", "mode"))
    kb.row(_b(f"⏱ Мин. интервал: {fmt_interval(rt.min_interval)}", "minint"),
           _b(f"🔢 Лимит: {rt.max_searches}", "maxs"))
    kb.row(_b("📢 Рассылка всем", "bc"), _b("💾 Копия бота", "vault"))
    kb.row(_b("🩺 Самопроверка", "doctor"), _b("🔄 Обновить", "home"))
    return "\n".join(lines), kb.as_markup()


async def _edit(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass


async def _send_backup(cb: CallbackQuery) -> None:
    """Отдельный файл с базой: отслеживания, избранное, настройки. Восстановить — прислать его боту."""
    await cb.answer("💾 Готовлю копию…")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"avito-{datetime.now():%Y-%m-%d_%H-%M}.sqlite3"
        try:
            await backup_db(path)
            await cb.bot.send_document(
                cb.from_user.id, FSInputFile(path),
                caption="💾 <b>Резервная копия базы</b>: пользователи, отслеживания, избранное, настройки и прокси — "
                        "<b>никому не пересылайте</b>.\n\nВосстановить: перешлите этот файл мне, я спрошу и подниму всё из него.")
        except Exception as exc:
            log.exception("Не удалось сделать резервную копию")
            await cb.message.answer(f"⚠️ Не получилось сделать копию: {escape(str(exc)[:200])}")


# --------------------------------------------------------------- 💾 копия бота

async def vault_view(vault: Vault) -> tuple[str, InlineKeyboardMarkup]:
    st, kb = await vault.state(), InlineKeyboardBuilder()
    if not vault.supported:
        kb.row(_b("⬅️ Назад", "home"))
        return "💾 <b>Копия бота</b>\n\nБаза лежит на отдельном сервере, копии делайте его средствами.", kb.as_markup()
    auto = not st.get("off")
    at = datetime.fromtimestamp(st["at"], timezone.utc).replace(tzinfo=None) if st.get("at") else None
    lines = ["💾 <b>Копия бота</b>\n",
             "Отслеживания, сделки и настройки я сам сохраняю файлом сюда, в чат с владельцем. Хостинг сотрёт данные или вы "
             "переедете на другой — запустите бота с тем же токеном, и он поднимет всё сам.\n",
             "Автокопия: " + ("✅ включена" if auto else "⏸ выключена"),
             f"Последняя: {vault.local(at)}, {max(1, st.get('size', 0) >> 10)} КБ" if at else
             "Копии пока нет: появится, как только будет что сохранять.",
             "\n<i>Есть файл копии? Просто пришлите его мне.</i>"]
    kb.row(_b("🔄 Сохранить сейчас", "vsave"), _b("📄 Отдельным файлом", "backup"))
    kb.row(_b("⏸ Выключить автокопию" if auto else "✅ Включить автокопию", "vauto"))
    kb.row(_b("⬅️ Назад", "home"))
    return "\n".join(lines), kb.as_markup()


async def _vault_action(cb: CallbackQuery, a: str, vault: Vault, rt: Runtime) -> None:
    note = ""
    if a == "vauto":
        await vault.set_auto(bool((await vault.state()).get("off")))
    elif a == "vsave":
        try:
            note = "💾 Копия обновлена" if await vault.save() else "Не получилось сохранить копию"
        except Exception as exc:
            log.warning("Копия по кнопке не сохранилась: %s", exc)
            note = "Не получилось: Telegram не принял файл. Попробуйте чуть позже"
    elif a == "vno":
        vault.discard()
        await _edit(cb, "Оставил всё как есть.", InlineKeyboardMarkup(inline_keyboard=[]))
        await cb.answer()
        return
    elif a == "vrest":
        if not _may_restore(cb.from_user.id, rt):
            await cb.answer("Восстановить бота может только владелец", show_alert=True)
            return
        await cb.answer("♻️ Восстанавливаю…")
        try:
            await vault.apply()
        except BadBackup as exc:
            await _edit(cb, f"⚠️ Не вышло: {escape(str(exc))}.", InlineKeyboardMarkup(inline_keyboard=[]))
            return
        except Exception as exc:
            log.exception("Восстановление не удалось")
            await _edit(cb, f"⚠️ Не вышло, прежние данные на месте: {escape(str(exc)[:200])}", InlineKeyboardMarkup(inline_keyboard=[]))
            return
        if not rt.is_admin(cb.from_user.id):                 # копия другого владельца — бот остаётся вашим
            await rt.claim_owner(cb.from_user.id)
        g = await repo.search_stats()
        await _edit(cb, f"♻️ <b>Готово.</b> Отслеживаний: {g['searches']}, работают {g['active']}. Продолжаю следить.",
                    InlineKeyboardMarkup(inline_keyboard=[]))
        return
    text, kb = await vault_view(vault)
    await _edit(cb, text, kb)
    await cb.answer(note)


# --------------------------------------------------------------- 🩺 самопроверка

_dossier: dict[int, tuple[datetime, bytes]] = {}          # человек → последняя проверка: архив собираем сразу, шлём по кнопке
_examining: set[int] = set()


async def _doctor(cb: CallbackQuery, a: str, rt: Runtime, monitor: Monitor, vault: Vault) -> None:
    uid = cb.from_user.id
    if a == "docfile":
        at, data = _dossier.get(uid, (datetime.min, b""))
        if not data:
            await cb.answer("Файл устарел. Запустите самопроверку ещё раз", show_alert=True)
            return
        await cb.answer("📄 Отправляю…")
        await cb.bot.send_document(
            uid, BufferedInputFile(data, f"samoproverka-{at:%d-%m-%H-%M}.zip"),
            caption="📄 Отчёт и страницы, которые я увидел. Токена, прокси и адреса сервера внутри нет.\n\n"
                    "Этот файл можно отдать тому, кто поддерживает бота: по нему видно, что поменялось на сайте.")
        return
    if uid in _examining:
        await cb.answer("Уже проверяю, это займёт до минуты")
        return
    _examining.add(uid)
    try:
        await cb.answer()
        note = await cb.bot.send_message(uid, "🩺 Открываю Авито и Дром так же, как при обычной проверке. Займёт до минуты…")
        checks = await doctor.run(await repo.get_user(uid), monitor.fetcher)
        text = doctor.report(checks, len(rt.proxies), await _surroundings(rt, monitor, vault))
        data = await asyncio.to_thread(doctor.dossier, checks, text, [rt.settings.BOT_TOKEN, *rt.proxies, *map(_host, rt.proxies)])
        _dossier.clear()                                          # храним только последний: страницы большие
        _dossier[uid] = (datetime.now(rt.settings.tz), data)
        kb = InlineKeyboardBuilder()
        kb.row(_b("📄 Файл с подробностями", "docfile"))
        kb.row(_b("🔄 Проверить ещё раз", "doctor"), _b("⬅️ Назад", "home"))
        await cb.bot.edit_message_text(text, chat_id=uid, message_id=note.message_id, reply_markup=kb.as_markup(),
                                       link_preview_options=NO_PREVIEW)
    finally:
        _examining.discard(uid)


def _host(proxy: str) -> str:
    return proxy.rsplit("@", 1)[-1].split("://")[-1]


async def _surroundings(rt: Runtime, monitor: Monitor, vault: Vault) -> list[str]:
    """То, без чего бот работает хуже: приложение, копия, запасной браузер."""
    out = []
    if rt.settings.app_url:
        from ...web.server import probe
        out.append("📱 " + await probe(rt.settings.app_url, rt.settings.port))
    else:
        out.append("📱 Приложение не включено. Как включить: /app")
    st = await vault.state()
    if vault.supported:
        at = datetime.fromtimestamp(st["at"], timezone.utc).replace(tzinfo=None) if st.get("at") else None
        out.append("💾 " + ("⚠️ Автокопия выключена: сотрёт хостинг данные — восстановить будет не из чего" if st.get("off") else
                            f"✅ Копия от {vault.local(at)}" if at else "Копии пока нет: появится, когда будет что сохранять"))
    f = monitor.fetcher
    if not f.roomy:
        out.append("🌍 Запасной браузер выключен: на этом тарифе мало памяти. Если сайт не пускает — поможет только прокси")
    elif f.browser.available is False:
        out.append("🌍 Запасной браузер не установлен. Это нормально, пока сайты пускают и без него")
    return out


def _may_restore(user_id: int, rt: Runtime) -> bool:
    return user_id == rt.owner_id or user_id in rt.settings.admin_ids


@router.message(F.document.func(lambda d: d is not None and (d.file_name or "").lower().endswith(BACKUP_FILES)))
async def got_backup(message: Message, rt: Runtime, vault: Vault) -> None:
    """Владелец прислал файл копии: проверяем, показываем, что внутри, и спрашиваем."""
    if not _may_restore(message.from_user.id, rt) or not vault.supported:
        await message.answer("Восстановить бота из копии может только владелец.")
        return
    if (message.document.file_size or 0) > 20 * 1024 * 1024:
        await message.answer("Файл больше 20 МБ, Telegram не отдаёт такие ботам. Остановите бота, положите файл в папку "
                             "<code>data</code> под именем <code>avito.sqlite3</code> и запустите снова.")
        return
    try:
        info = await vault.fetch(message.document.file_id)
    except BadBackup as exc:
        await message.answer(f"⚠️ Не могу взять этот файл: {escape(str(exc))}.")
        return
    g = await repo.search_stats()
    kb = InlineKeyboardBuilder()
    kb.row(_b("♻️ Восстановить", "vrest"), _b("Отмена", "vno"))
    await message.answer(f"♻️ <b>Восстановить бота из этой копии?</b>\n\nВ копии{' от ' + vault.local(info.at) if info.at else ''}: "
                         f"отслеживаний {info.searches}, сделок {info.deals}, людей с доступом {info.users}.\n"
                         f"Сейчас отслеживаний {g['searches']}.\n\n"
                         "Всё, что есть сейчас, заменится содержимым копии.", reply_markup=kb.as_markup())


@router.message(Command("admin"))
async def cmd_admin(message: Message, is_admin: bool, rt: Runtime, monitor: Monitor) -> None:
    if is_admin:
        text, kb = await home_view(rt, monitor)
        await message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


@router.callback_query(AdmCB.filter())
async def cb_admin(cb: CallbackQuery, callback_data: AdmCB, is_admin: bool, rt: Runtime, monitor: Monitor,
                   state: FSMContext, vault: Vault) -> None:
    if not is_admin:
        await cb.answer("Только для администратора", show_alert=True)
        return
    a, v = callback_data.action, callback_data.v
    note = ""
    if a == "backup":
        await _send_backup(cb)
        return
    if a in {"doctor", "docfile"}:
        await _doctor(cb, a, rt, monitor, vault)
        return
    if a in {"vault", "vsave", "vauto", "vrest", "vno"}:
        await _vault_action(cb, a, vault, rt)
        return
    if a == "invoff":
        await rt.revoke_invites()
        note = "Все неиспользованные приглашения отозваны"
    elif a == "mode":
        modes = MODES if monitor.fetcher.roomy else MODES[:2]          # на маленьком тарифе браузеру не хватит памяти
        await rt.set_fetch_mode(modes[(modes.index(rt.fetch_mode) + 1) % len(modes)] if rt.fetch_mode in modes else "auto")
        note = MODE_TITLES[rt.fetch_mode] if monitor.fetcher.roomy else "Режим сменил. Браузер недоступен: на тарифе мало памяти"
    elif a == "minint":
        cur = rt.min_interval
        await rt.set_limit("min_interval", MIN_INTERVALS[(MIN_INTERVALS.index(cur) + 1) % len(MIN_INTERVALS)]
                           if cur in MIN_INTERVALS else 120)
        note = f"Минимальный интервал: {fmt_interval(rt.min_interval)}"
    elif a == "maxs":
        cur = rt.max_searches
        await rt.set_limit("max_searches", MAX_SEARCHES[(MAX_SEARCHES.index(cur) + 1) % len(MAX_SEARCHES)]
                           if cur in MAX_SEARCHES else 10)
        note = f"Лимит отслеживаний на человека: {rt.max_searches}"
    elif a == "inv":
        code = await rt.new_invite()
        me = await cb.bot.me()
        link = f"https://t.me/{me.username}?start=inv_{code}"
        kb = InlineKeyboardBuilder()
        kb.row(_b("🎟 Ещё одно приглашение", "inv"))
        if len(rt.active_invites()) > 1:
            kb.row(_b(f"🗑 Отозвать все неиспользованные ({len(rt.active_invites())})", "invoff"))
        kb.row(_b("⬅️ Назад", "home"))
        await _edit(cb, "🎟 <b>Одноразовое приглашение</b>\n\n"
                        f"<code>{link}</code>\n\n"
                        "• сработает для <b>одного</b> человека — потом ссылка сгорает;\n"
                        "• действует 7 дней;\n"
                        "• когда человек зайдёт, я сообщу.\n\n"
                        "<i>Нажмите на ссылку, чтобы скопировать, и отправьте её тому, кого приглашаете.</i>",
                    kb.as_markup())
        await cb.answer()
        return
    elif a == "unban":
        await rt.set_banned(int(v), False)
        note = "Снова может отправить заявку"
        a = "users"
    elif a == "users" or a.startswith("u"):
        if a == "ua":
            u = await repo.get_user(int(v))
            if u and int(v) != rt.owner_id:
                await repo.set_user_allowed(int(v), not u.is_allowed)
                note = "Доступ выдан" if not u.is_allowed else "Доступ закрыт, отслеживания на паузе"
        elif a == "uadm" and int(v) != rt.owner_id:
            await rt.set_admin(int(v), not rt.is_admin(int(v)))
            note = "Права администратора изменены"
        elif a == "uban" and int(v) != rt.owner_id:
            await repo.set_user_allowed(int(v), False)
            await rt.set_banned(int(v), True)
            note = "⛔ Заблокирован: бот больше не будет ему отвечать"
        rows = await repo.list_users(30)
        lines = ["👥 <b>Пользователи</b> (последние 30)\n"
                 "✅ — есть доступ, 🔒 — нет, 👑 — админ, ⛔ — отклонён, 🚫 — сам заблокировал бота\n"]
        kb = InlineKeyboardBuilder()
        for u, n in rows:
            mark = "👑" if rt.is_admin(u.id) else ("✅" if u.is_allowed else "🔒")
            if u.id in rt.banned:
                mark = "⛔"
            elif u.is_blocked_bot:
                mark = "🚫"
            name = escape((u.full_name or "—")[:25]) + (f" @{escape(u.username)}" if u.username else "")
            lines.append(f"{mark} {name} · <code>{u.id}</code> · отслеживаний {n}")
            if u.id == rt.owner_id:
                continue
            short = (u.full_name or str(u.id))[:16]
            if u.id in rt.banned:
                kb.row(_b(f"↩️ Разбанить: {short}", "unban", u.id))
            else:
                kb.row(_b(f"{'🔒 Закрыть' if u.is_allowed else '✅ Пустить'}: {short}", "ua", u.id),
                       _b("👑 Админ" if not rt.is_admin(u.id) else "Снять админа", "uadm", u.id),
                       _b("⛔", "uban", u.id))
        kb.row(_b("⬅️ Назад", "home"))
        await _edit(cb, fit(lines), kb.as_markup())
        await cb.answer(note)
        return
    elif a in {"px", "pxdel", "pxclr", "pxtest"}:
        if a == "pxdel":
            proxies = list(rt.proxies)
            if v.isdigit() and int(v) < len(proxies):
                proxies.pop(int(v))
                await rt.set_proxies(proxies)
                note = "Прокси удалён"
        elif a == "pxclr":
            await rt.set_proxies([])
            note = "Все прокси удалены — работаю напрямую"
        results: dict[int, str] = {}
        if a == "pxtest":
            await cb.answer("🧪 Проверяю прокси…")
            checks = await asyncio.gather(*(monitor.fetcher.test_proxy(p) for p in rt.proxies or [None]),
                                          return_exceptions=True)
            for i, r in enumerate(checks):
                results[i] = "— " + (r[1] if not isinstance(r, BaseException) else f"❌ {str(r)[:60]}")
        text, kb = _proxies_view(rt, results)
        await _edit(cb, text, kb)
        if a != "pxtest":
            await cb.answer(note)
        return
    elif a == "pxadd":
        await state.set_state(AdminForm.proxies)
        await cb.answer()
        await cb.message.answer("🌐 Пришлите прокси — по одному в строке. Подходит любой формат:\n"
                                "<code>http://user:pass@1.2.3.4:8000</code>\n<code>1.2.3.4:8000:user:pass</code>\n"
                                "<code>user:pass@1.2.3.4:8000</code>\n<code>socks5://1.2.3.4:1080</code>\n\n"
                                "Лучше всего — мобильные или резидентские прокси России.", reply_markup=cancel_menu())
        return
    elif a == "bc":
        await state.set_state(AdminForm.broadcast)
        await cb.answer()
        await cb.message.answer("📢 Пришлите текст рассылки — его получат все пользователи с доступом.",
                                reply_markup=cancel_menu())
        return
    text, kb = await home_view(rt, monitor)
    await _edit(cb, text, kb)
    await cb.answer(note)


def _proxies_view(rt: Runtime, results: dict[int, str]) -> tuple[str, InlineKeyboardMarkup]:
    lines = ["🌐 <b>Прокси для Авито и Дрома</b>\n"]
    if not rt.proxies:
        lines.append("Прокси не заданы — запросы идут напрямую с сервера. Если сайты начнут ограничивать доступ, "
                     "добавьте мобильные или резидентские прокси России.")
        if results:
            lines.append(f"\nПрямое соединение: {escape(results.get(0, ''))}")
    for i, p in enumerate(rt.proxies):
        safe = p.split("@")[-1]
        lines.append(f"{i + 1}. <code>{escape(safe)}</code> {escape(results.get(i, ''))}")
    kb = InlineKeyboardBuilder()
    for i, _ in enumerate(rt.proxies[:20]):
        kb.button(text=f"❌ {i + 1}", callback_data=AdmCB(action="pxdel", v=str(i)))
    kb.adjust(5)
    kb.row(_b("➕ Добавить", "pxadd"), _b("🧪 Проверить", "pxtest"))
    if rt.proxies:
        kb.row(_b("🗑 Удалить все", "pxclr"))
    kb.row(_b("⬅️ Назад", "home"))
    return fit(lines, more="…"), kb.as_markup()


@router.message(AdminForm.proxies, F.text, ~F.text.in_(MENU_BUTTONS))
async def add_proxies(message: Message, state: FSMContext, is_admin: bool, rt: Runtime) -> None:
    if not is_admin:
        return
    ok, bad = parse_proxy_lines(message.text)
    if not ok:
        await message.answer("Не нашёл ни одного прокси. Пример: <code>1.2.3.4:8000:user:pass</code>")
        return
    merged = list(dict.fromkeys(rt.proxies + ok))
    await rt.set_proxies(merged)
    await state.clear()
    try:
        await message.delete()  # не оставляем пароли от прокси в переписке
    except TelegramBadRequest:
        pass
    text = f"✅ Добавлено прокси: {len(ok)}. Всего: {len(merged)}."
    if bad:
        text += "\nНе понял строки:\n" + "\n".join(f"• <code>{escape(b[:60])}</code>" for b in bad[:10])
    await message.answer(text, reply_markup=main_menu())
    view, kb = _proxies_view(rt, {})
    await message.answer(view, reply_markup=kb)


@router.message(AdminForm.broadcast, F.text, ~F.text.in_(MENU_BUTTONS))
async def broadcast(message: Message, state: FSMContext, is_admin: bool) -> None:
    if not is_admin:
        return
    await state.clear()
    rows = await repo.list_users(10_000)
    sent = 0
    for u, _ in rows:
        if not u.is_allowed or u.is_blocked_bot:
            continue
        try:
            await message.bot.send_message(u.id, f"📢 {escape(message.text)}")
            sent += 1
        except Exception:
            pass
        await asyncio.sleep(0.05)
    await message.answer(f"📢 Рассылка отправлена: {sent} пользователям.", reply_markup=main_menu())


# --------------------------------------------------------------- команды (для тех, кто любит текстом)

@router.message(Command("users"))
async def cmd_users(message: Message, is_admin: bool) -> None:
    if not is_admin:
        return
    rows = await repo.list_users(50)
    lines = [f"👥 <b>Пользователи</b> ({len(rows)}):"]
    for u, n in rows:
        mark = "🚫" if u.is_blocked_bot else ("✅" if u.is_allowed else "🔒")
        name = escape(u.full_name or "—") + (f" @{escape(u.username)}" if u.username else "")
        lines.append(f"{mark} <code>{u.id}</code> {name} — отслеживаний {n}")
    await message.answer(fit(lines))


@router.message(Command("allow", "deny"))
async def cmd_allow(message: Message, command: CommandObject, is_admin: bool, rt: Runtime) -> None:
    if not is_admin:
        return
    arg = (command.args or "").strip()
    if not arg.lstrip("-").isdigit():
        await message.answer(f"Формат: /{command.command} <code>ID</code>")
        return
    allow = command.command == "allow"
    await repo.set_user_allowed(int(arg), allow)
    if allow:
        await rt.set_banned(int(arg), False)
    await message.answer(("✅ Доступ выдан " if allow else "⛔ Доступ закрыт ") + f"<code>{arg}</code>")
    if allow:
        try:
            await message.bot.send_message(int(arg), "✅ Вам открыт доступ к боту. Нажмите /start")
        except Exception:
            pass


@router.callback_query(AdminCB.filter(F.action == "ban"))
async def cb_ban(cb: CallbackQuery, callback_data: AdminCB, is_admin: bool, rt: Runtime) -> None:
    if not is_admin:
        await cb.answer()
        return
    await repo.set_user_allowed(callback_data.uid, False)
    await rt.set_banned(callback_data.uid, True)
    await cb.answer("Отклонено")
    try:
        await cb.message.edit_text(cb.message.html_text + "\n\n🚫 Отклонено — бот больше не будет ему отвечать")
    except TelegramBadRequest:
        pass


@router.callback_query(AdminCB.filter(F.action == "allow"))
async def cb_allow(cb: CallbackQuery, callback_data: AdminCB, is_admin: bool, rt: Runtime) -> None:
    if not is_admin:
        await cb.answer()
        return
    await rt.set_banned(callback_data.uid, False)
    await repo.set_user_allowed(callback_data.uid, True)
    await cb.answer("Доступ выдан")
    try:
        await cb.message.edit_text(cb.message.html_text + "\n\n✅ Доступ выдан")
    except TelegramBadRequest:
        pass
    try:
        await cb.bot.send_message(callback_data.uid, "✅ Вам открыт доступ к боту. Нажмите /start")
    except Exception:
        pass
