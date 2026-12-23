from datetime import datetime

from avitobot.avito.parser import BlockedError
from avitobot.db import repo
from avitobot.monitor.service import Monitor, in_quiet

from .fixtures import card, search_page

URL = "https://www.avito.ru/moskva/telefony?q=iphone&s=104"


async def _setup(db, bot, fetcher, cfg, **search_fields):
    await repo.get_or_create_user(1, "u", "User", True)
    search = await repo.create_search(1, "iPhone", URL, 300)
    if search_fields:
        await repo.update_search(search.id, **search_fields)
    return Monitor(bot, fetcher, cfg), search.id


async def _check(monitor, sid):
    return await monitor.check(await repo.get_search(sid))


def test_quiet_hours():
    assert in_quiet(23, 23, 8) and in_quiet(3, 23, 8) and not in_quiet(8, 23, 8) and not in_quiet(12, 23, 8)
    assert in_quiet(2, 1, 7) and not in_quiet(0, 1, 7)
    assert not in_quiet(3, None, None)


async def test_first_run_then_only_new(db, bot, fake_session, fetcher, cfg):
    monitor, sid = await _setup(db, bot, fetcher, cfg)
    fetcher.pages[URL] = search_page([card("1", "iPhone 12", 30000), card("2", "iPhone 13", 45000)])

    res = await _check(monitor, sid)
    assert res.ok and res.first_run and res.total == 2
    texts = fake_session.texts()
    assert len(texts) == 1 and "запомнил 2 объявлений" in texts[0]

    fake_session.clear()
    fetcher.pages[URL] = search_page([card("3", "iPhone 14", 60000, "Состояние идеальное"),
                                      card("1", "iPhone 12", 30000), card("2", "iPhone 13", 45000)])
    res = await _check(monitor, sid)
    assert res.new == 1 and res.sent == 1
    photo = fake_session.sent("SendPhoto")
    assert len(photo) == 1
    assert "iPhone 14" in photo[0]["caption"] and "60 000 ₽" in photo[0]["caption"]
    buttons = [b["text"] for row in photo[0]["reply_markup"]["inline_keyboard"] for b in row]
    assert "💬 Вопросы продавцу" in buttons and "⭐ В избранное" in buttons

    # повторная проверка той же выдачи — ничего не шлём
    fake_session.clear()
    res = await _check(monitor, sid)
    assert res.new == 0 and not fake_session.sent()
    s = await repo.get_search(sid)
    assert s.checks == 3 and s.found == 1 and s.next_check_at > s.last_check_at


async def test_filters_old_items_and_price_drop(db, bot, fake_session, fetcher, cfg):
    monitor, sid = await _setup(db, bot, fetcher, cfg, exclude_words="разбит", max_price=50000)
    fetcher.pages[URL] = search_page([card("1", "iPhone 12", 30000)])
    await _check(monitor, sid)
    fake_session.clear()

    fetcher.pages[URL] = search_page([
        card("2", "iPhone 13 разбит экран", 10000),
        card("3", "iPhone 15 Pro", 90000),
        card("4", "iPhone 11 поднятое", 15000, date="5 дней назад"),
        card("5", "iPhone 13 mini", 35000),
        card("1", "iPhone 12", 25000),  # цена снизилась
    ])
    res = await _check(monitor, sid)
    assert res.new == 4 and res.sent == 1
    assert res.skipped == {"стоп-слова": 1, "цена выше диапазона": 1, "старое (поднятое/VIP)": 1}
    assert res.price_drops == 1
    captions = [p["caption"] for p in fake_session.sent("SendPhoto")]
    assert any("iPhone 13 mini" in c for c in captions)
    drop = next(c for c in captions if "iPhone 12" in c)
    assert drop.startswith("📉") and "<s>30 000 ₽</s>" in drop and "−17%" in drop


async def test_quiet_hours_digest(db, bot, fake_session, fetcher, cfg):
    monitor, sid = await _setup(db, bot, fetcher, cfg)
    hour = monitor.now_local().hour
    await repo.update_user(1, quiet_from=hour, quiet_to=(hour + 1) % 24)
    fetcher.pages[URL] = search_page([card("1", "iPhone 12", 30000)])
    await _check(monitor, sid)
    fake_session.clear()
    fetcher.pages[URL] = search_page([card(str(i), f"iPhone {i}", 1000 * i) for i in range(2, 9)])
    res = await _check(monitor, sid)
    assert res.new == 7 and res.sent == 0 and not fake_session.sent()

    await repo.update_user(1, quiet_from=None, quiet_to=None)
    await monitor.flush_pending()
    texts = fake_session.texts()
    assert len(texts) == 1 and "Пока вы отдыхали" in texts[0] and texts[0].count("🆕") == 7
    await monitor.flush_pending()
    assert len(fake_session.texts()) == 1  # очередь очищена


async def test_errors_backoff_and_404(db, bot, fake_session, fetcher, cfg):
    monitor, sid = await _setup(db, bot, fetcher, cfg)
    fetcher.error = BlockedError("Доступ ограничен: проблема с IP")
    for _ in range(5):
        res = await _check(monitor, sid)
        assert not res.ok
    s = await repo.get_search(sid)
    assert s.error_streak == 5 and "ограничил" in s.last_error
    assert (s.next_check_at - s.last_check_at).total_seconds() == 3600
    assert not any("не удаётся проверить" in t for t in fake_session.texts())      # о блокировке — одно сообщение на сайт, позже
    await repo.update_search(sid, error_streak=4)
    fetcher.error = ConnectionError("нет сети")
    await _check(monitor, sid)
    assert any("не удаётся проверить уже 5 раз" in t for t in fake_session.texts())

    fetcher.error = None
    fetcher.pages[URL] = search_page([card("1", "iPhone", 1)])
    await _check(monitor, sid)
    assert (await repo.get_search(sid)).error_streak == 0

    # 404 у работавшего отслеживания бывает случайным: останавливаем только с третьего раза подряд
    fetcher.pages.clear()
    for active in (True, True, False):
        res = await _check(monitor, sid)
        assert not res.ok and (await repo.get_search(sid)).is_active is active


async def test_user_blocked_bot_pauses_searches(db, bot, fake_session, fetcher, cfg, monkeypatch):
    from aiogram.exceptions import TelegramForbiddenError
    monitor, sid = await _setup(db, bot, fetcher, cfg)

    async def forbidden(*a, **kw):
        raise TelegramForbiddenError(method=None, message="bot was blocked by the user")
    monkeypatch.setattr(fake_session, "make_request", forbidden)
    fetcher.pages[URL] = search_page([card("1", "iPhone", 100)])
    await _check(monitor, sid)
    user = await repo.get_user(1)
    assert user.is_blocked_bot
    assert await repo.due_searches(datetime(2100, 1, 1)) == []
    # разблокировал и написал боту — проверки продолжаются сами, включать каждое отслеживание заново не нужно
    await repo.get_or_create_user(1, "u", "User", True)
    assert [s.id for s in await repo.due_searches(datetime(2100, 1, 1))] == [sid]
