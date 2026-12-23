from __future__ import annotations

from datetime import datetime
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from ... import sites
from ...db import repo
from ...db.models import User
from ...monitor.service import Monitor
from ..cards import fit
from ..keyboards import BTN_CANCEL, BTN_HELP, BTN_STATUS, main_menu

router = Router(name="start")

HELP = """👋 <b>Авито + Дром монитор</b> — следит за объявлениями и помогает купить выгодно.

⚡ <b>Самый быстрый старт — просто напишите, что ищете:</b>
<code>iphone 13 до 50к москва</code>
<code>камри от 2018 до 2 млн новосибирск автомат</code>
Или нажмите <b>«➕ Новое отслеживание»</b> и выберите всё кнопками. Дальше приходят только <b>новые</b> объявления.

<b>Что приходит</b>
• 🏅 Оценка каждого объявления 0–100 и за что она
• 📊 Цена против похожих — та же модель, память, год
• ⚠️ Риски: предоплата, залог, дубликат ПТС, копия…
• 📉 Снижение цены — и у виденных, и у ⭐ избранных
• 🔓 Бронь сняли — подходящее объявление снова можно купить

<b>Что не приходит</b> — 🧹 фильтр шлака
Перекупы, салоны, «куплю», чехлы вместо телефона, копии, заблокированные, перевыложенные, мошенники, битые.
🔬 Перед отправкой бот открывает объявление и читает <b>весь</b> текст. Отсеянное можно посмотреть и вернуть.

<b>Настройка под себя</b>
• 🎛 <b>Фильтры</b> отслеживания — видно, сколько объявлений пройдёт прямо сейчас
• 👎 <b>«Не то»</b> под объявлением — бот сам подстроит фильтры: продавец, цена, слово
• 💡 Отслеживание молчит или заваливает — бот сам скажет почему и предложит поправку
• ⚙️ Отдельные настройки для 🟢 Авито и 🚗 Дрома, 🌙 тихие часы, 📅 сводка дня

<b>Когда нашли своё</b>
💬 <b>Вопросы продавцу</b>: «Актуально?», «Можно посмотреть?», «Какое состояние?» — бот предложит то, чего нет в тексте.
Работает и по ссылке на любое объявление.
🤝 <b>Торг</b>: с какой цены начать и чем её объяснить.
⭐ <b>Избранное</b>: этап сделки, заметка, напоминание и 🎯 цена, которую ждёте.
📋 <b>На встречу</b> — что проверить у телефона, машины, квартиры: список с галочками в сделке.
🛡 <b>Не обманывают ли?</b> /check — пришлите сообщение или ссылку продавца, скажу, на что похоже.
💹 <b>Сколько стоит?</b> — цены на любой товар прямо сейчас, без отслеживания.

<b>Команды</b>: /home, /new, /price, /searches, /favorites, /check, /digest, /app, /settings, /status, /cancel
<i>До {max_searches} отслеживаний на человека.</i>"""

WELCOME = "👋 <b>Авито + Дром монитор</b> — слежу за объявлениями и помогаю купить выгодно."

OWNER_HELLO = """👑 <b>Вы — владелец бота.</b>
Бот закрыт: посторонние его не видят, а их заявки приходят вам с кнопками «✅ Пустить» / «🚫 Отклонить».
Всё уже настроено и работает. Если захотите:
• пригласить человека — одноразовая ссылка в ⚙️ Настройки → 🛠 Администрирование (или /admin)
• добавить прокси, поменять лимиты — там же
• настроить Авито и Дром под себя — ⚙️ Настройки → 🟢 Авито / 🚗 Дром"""


def help_text(rt) -> str:
    return HELP.format(max_searches=rt.max_searches)


@router.message(CommandStart())
@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_start(message: Message, state: FSMContext, rt, user: User, monitor: Monitor, just_owner: bool = False,
                    invited: bool = False) -> None:
    from .home import show_home
    await state.clear()
    if not (message.text or "").startswith("/start"):
        await message.answer(help_text(rt), reply_markup=main_menu())
        return
    await message.answer(WELCOME, reply_markup=main_menu())
    if just_owner:
        await message.answer(OWNER_HELLO)
    elif invited:
        await message.answer("🎉 Приглашение принято — доступ открыт.")
        who = escape(message.from_user.full_name) + (f" (@{escape(message.from_user.username)})"
                                                     if message.from_user.username else "")
        for admin in rt.admins:
            try:
                await message.bot.send_message(admin, f"🎟 По приглашению зашёл: {who}, ID <code>{message.from_user.id}</code>")
            except Exception:
                pass
    await show_home(message, user, rt, monitor)


@router.message(Command("cancel"))
@router.message(F.text == BTN_CANCEL)
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Отменено.", reply_markup=main_menu())


def _ago(dt: datetime | None) -> str:
    if not dt:
        return "ещё не было"
    sec = int((repo.utcnow() - dt).total_seconds())
    if sec < 60:
        return "только что"
    if sec < 3600:
        return f"{sec // 60} мин назад"
    return f"{sec // 3600} ч назад" if sec < 172_800 else f"{sec // 86400} дн назад"


@router.message(Command("status"))
@router.message(F.text == BTN_STATUS)
async def cmd_status(message: Message, user: User, monitor: Monitor, is_admin: bool) -> None:
    await message.answer(await status_text(user, monitor, is_admin))


async def status_text(user: User, monitor: Monitor, is_admin: bool) -> str:
    stats = await repo.search_stats(user.id)
    searches = await repo.list_searches(user.id)
    lines = ["📊 <b>Статус</b>\n",
             f"Мониторинг: {'🟢 работает' if monitor.alive else '🔴 остановлен'}",
             f"Ваши отслеживания: {stats['active']} активных из {stats['searches']}",
             f"Объявлений в базе: {stats['items']}"]
    for s in searches:
        icon = "🟢" if s.is_active and not s.error_streak else ("🟠" if s.is_active else "⏸")
        line = (f"\n{icon} <b>{escape(s.name)}</b>\n   проверка {_ago(s.last_check_at)}, в выдаче {s.last_count}, "
                f"прислано {s.found}" + (f", 🧹 отсеяно {s.junk_total}" if s.junk_total else ""))
        if s.last_error:
            line += f"\n   ⚠️ {escape(s.last_error[:120])}"
        lines.append(line)
    if is_admin:
        f = monitor.fetcher
        g = await repo.search_stats()
        lines.append(f"\n<b>Админ</b>: пользователей {g['users']}, отслеживаний {g['active']}/{g['searches']}")
        lines.append(f"Запросы: {f.stats['requests']} (ок {f.stats['ok']}, блок {f.stats['blocked']}, "
                     f"ошибок {f.stats['errors']}, браузер {f.stats['browser']}, кэш {f.stats['cache']})")
        lines.append(f"Режим загрузки: {f.mode}; отправлено карточек: {monitor.total_sent}; "
                     f"проверено целиком: {monitor.total_deep}")
        paused = [sites.NAMES[x] for x in sites.NAMES if monitor.deep_paused(x)]
        if paused:
            lines.append(f"🔬 Полная проверка на паузе ({', '.join(paused)}): сайт ограничивал доступ")
        summary = f.pool_summary() if hasattr(f, "pool_summary") else f.pool.summary()
        lines.extend("   " + escape(x) for x in summary)
        if f.last_error:
            lines.append(f"Последняя ошибка: {escape(f.last_error[:200])}")
    return fit(lines, more="…")
