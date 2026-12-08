from __future__ import annotations

from datetime import datetime
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from ...db import repo
from ...db.models import User
from ...monitor.service import Monitor
from ..keyboards import BTN_CANCEL, BTN_HELP, BTN_STATUS, main_menu

router = Router(name="start")

HELP = """👋 <b>Авито + Дром монитор</b> — следит за объявлениями и помогает купить выгодно.

<b>Как начать — 30 секунд</b>
Нажмите <b>«➕ Новое отслеживание»</b> → выберите Авито или Дром → категорию или марку, город и цену.
Ссылки копировать не нужно — бот всё соберёт сам. Дальше будут приходить только <b>новые</b> объявления.

<b>Что умеет</b>
• 🟢 <b>Авито</b> — любые категории, 🚗 <b>Дром</b> — автомобили с фильтрами по году, пробегу, коробке, топливу, приводу
• 🔎 До {max_searches} отслеживаний, у каждого свой интервал, фильтры, звук
• 📊 Оценка цены относительно рынка, режим «🔥 только выгодные», аналитика по дням
• 📉 Снижение цены на уже виденные объявления
• 🧹 <b>Фильтр шлака</b>: не присылает перекупов, автосалоны, «куплю», аксессуары вместо товара,
  перевыложенные объявления, мошенников, битые авто и проблемы с документами — отдельно для Авито и Дрома
• ⚠️ Подозрительные объявления (предоплата, «я в другом городе», мессенджеры)
• 🧠 Что продавец <b>не указал</b> — и 💬 <b>готовые вопросы продавцу</b>:
  «Актуально?», «Можно посмотреть?», «Когда удобно?», «Какое состояние?», ПТС, ДТП…
  Отметили галочками → бот собрал вежливое сообщение → «📋 Скопировать»
• 🔗 Пришлите ссылку на <b>объявление</b> — разберу и подготовлю вопросы;
  ссылку на <b>выдачу</b> — добавлю как отслеживание
• ⚙️ Свои настройки для Авито и для Дрома: город, интервал, свежесть, снижение цены, звук, стоп-слова
• 🌙 Тихие часы, ⭐ избранное, 🙈 скрытие

<b>Команды</b>: /new — новое отслеживание, /searches — мои отслеживания, /favorites — избранное,
/settings — настройки, /status — статус, /cancel — отмена."""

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
async def cmd_start(message: Message, state: FSMContext, rt, just_owner: bool = False, invited: bool = False) -> None:
    await state.clear()
    await message.answer(help_text(rt), reply_markup=main_menu())
    if just_owner:
        await message.answer(OWNER_HELLO)
    elif invited:
        await message.answer("🎉 Приглашение принято — доступ открыт. Начните с «➕ Новое отслеживание».")
        who = escape(message.from_user.full_name) + (f" (@{escape(message.from_user.username)})"
                                                     if message.from_user.username else "")
        for admin in rt.admins:
            try:
                await message.bot.send_message(admin, f"🎟 По приглашению зашёл: {who}, ID <code>{message.from_user.id}</code>")
            except Exception:
                pass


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
        return f"{sec} с назад"
    if sec < 3600:
        return f"{sec // 60} мин назад"
    return f"{sec // 3600} ч назад"


@router.message(Command("status"))
@router.message(F.text == BTN_STATUS)
async def cmd_status(message: Message, user: User, monitor: Monitor, is_admin: bool) -> None:
    stats = await repo.search_stats(user.id)
    searches = await repo.list_searches(user.id)
    lines = ["📊 <b>Статус</b>\n",
             f"Мониторинг: {'🟢 работает' if monitor.alive else '🔴 остановлен'}",
             f"Ваши поиски: {stats['active']} активных из {stats['searches']}",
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
        lines.append(f"\n<b>Админ</b>: пользователей {g['users']}, поисков {g['active']}/{g['searches']}")
        lines.append(f"Запросы: {f.stats['requests']} (ок {f.stats['ok']}, блок {f.stats['blocked']}, "
                     f"ошибок {f.stats['errors']}, браузер {f.stats['browser']}, кэш {f.stats['cache']})")
        lines.append(f"Режим загрузки: {f.mode}; отправлено карточек: {monitor.total_sent}")
        summary = f.pool_summary() if hasattr(f, "pool_summary") else f.pool.summary()
        lines.extend("   " + escape(x) for x in summary)
        if f.last_error:
            lines.append(f"Последняя ошибка: {escape(f.last_error[:200])}")
    await message.answer("\n".join(lines))
