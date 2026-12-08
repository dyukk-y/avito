from __future__ import annotations

from datetime import datetime
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from ...config import Settings
from ...db import repo
from ...db.models import User
from ...monitor.service import Monitor
from ..keyboards import BTN_CANCEL, BTN_HELP, BTN_STATUS, main_menu

router = Router(name="start")

HELP = """👋 <b>Avito Monitor</b> — следит за Авито и помогает купить выгодно.

<b>Как начать</b>
1. Откройте Авито, выберите город, категорию и фильтры.
2. Скопируйте ссылку из адресной строки и пришлите её сюда — поиск добавится сам.
   Сортировку «по дате» бот поставит автоматически.
3. Первая проверка запомнит текущую выдачу, дальше придут только <b>новые</b> объявления.

<b>Что умеет</b>
• 🔎 До {max_searches} поисков одновременно, у каждого свой интервал и фильтры
• 💰 Диапазон цен, ✅ нужные слова, 🚫 стоп-слова («копия, разбит, на запчасти»)
• 📊 Оценка цены относительно рынка и режим «🔥 только дешевле рынка»
• 📉 Уведомления о снижении цены на уже виденные объявления
• ⚠️ Подсветка подозрительных объявлений (предоплата, «я в другом городе», мессенджеры)
• 🧠 Подсказка, что продавец <b>не указал</b> (состояние, комплект, ПТС, залог…)
• 💬 <b>Вопросы продавцу</b>: готовые вопросы под категорию — отметили галочками,
  бот собрал вежливое сообщение, кнопка «📋 Скопировать»
• 🔗 Пришлите ссылку на <b>одно объявление</b> — бот его разберёт и подготовит вопросы
• 🌙 Тихие часы: ночью уведомления копятся и приходят утром одной сводкой
• ⭐ Избранное и 🙈 скрытие неинтересных объявлений

<b>Команды</b>: /start — меню, /searches — поиски, /new — новый поиск, /settings — настройки, /status — статус, /cancel — отмена."""


def help_text(settings: Settings) -> str:
    return HELP.format(max_searches=settings.MAX_SEARCHES_PER_USER)


@router.message(CommandStart())
@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_start(message: Message, state: FSMContext, settings: Settings) -> None:
    await state.clear()
    await message.answer(help_text(settings), reply_markup=main_menu())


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
        line = f"\n{icon} <b>{escape(s.name)}</b>\n   проверка {_ago(s.last_check_at)}, в выдаче {s.last_count}, найдено {s.found}"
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
        lines.extend("   " + escape(x) for x in f.pool.summary())
        if f.last_error:
            lines.append(f"Последняя ошибка: {escape(f.last_error[:200])}")
    await message.answer("\n".join(lines))
