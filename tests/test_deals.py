"""Сделки, торг, история цен и рынок по дням."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from avitobot import actions as A
from avitobot.analysis.bargain import bargain
from avitobot.analysis.market import Market
from avitobot.analysis.price import compute_stats
from avitobot.avito.parser import Listing
from avitobot.db import repo
from avitobot.deals import REMINDERS, STAGES, remind_at, stage_label
from avitobot.monitor.service import Monitor

from .fixtures import card, search_page

URL = "https://www.avito.ru/moskva/telefony?q=iphone+13&s=104"


def ad(price=50000, text="Состояние хорошее", **kw) -> Listing:
    return Listing("1", "iPhone 13 128 ГБ", "https://www.avito.ru/x_1", price, description=text, **kw)


def market(median: int) -> Market:
    return Market(compute_stats([median - 1000, median - 500, median, median + 500, median + 1000], 5), "похожие")


# ------------------------------------------------------------------ торг

def test_bargain_uses_only_what_it_sees():
    b = bargain(ad())
    assert 0 < b.percent <= 8 and b.offer < b.aim < 50000 and b.chance == "средний"
    assert "Могу забрать сегодня" in b.message and "похожи" not in b.message.lower()        # цен похожих не знаем — и не выдумываем

    dear = bargain(ad(), market(43000), days=40, first_price=54000)
    assert dear.percent > b.percent and dear.chance == "высокий" and "43 000" in dear.message
    assert any("висит" in r for r in dear.reasons) and any("снижали" in r for r in dear.reasons)

    cheap = bargain(ad(38000, "Торг уместен"), market(48000))
    assert cheap.percent <= 4 and any("мягко" in r for r in cheap.reasons)
    assert bargain(ad(None)) is None and bargain(ad(100)) is None


@pytest.mark.parametrize("text,chance", [("Без торга!", "низкий"), ("Торг не уместен", "низкий"), ("торга не будет", "низкий"),
                                         ("Цена окончательная", "низкий"), ("Торг при осмотре", "средний"), ("Небольшой торг", "средний")])
def test_bargain_reads_the_seller(text, chance):
    b = bargain(ad(text=text))
    assert b.chance == chance and b.offer <= 50000 and b.aim >= b.offer


def test_company_gives_less():
    assert bargain(ad(seller_type="Компания")).percent < bargain(ad()).percent
    assert bargain(ad(), signature="Аня").message.endswith("Аня")


# ------------------------------------------------------------------ сделки

def test_reminder_times():
    noon, late = datetime(2026, 5, 5, 12, 0), datetime(2026, 5, 5, 22, 30)
    assert remind_at("1h", noon) == datetime(2026, 5, 5, 13, 0)
    assert remind_at("eve", noon).hour == 19 and remind_at("eve", noon).day == 5 and remind_at("eve", late).day == 6
    assert remind_at("tom", late).day == 6 and remind_at("3d", noon).day == 8
    assert all(remind_at(k, late) > late for k in REMINDERS)
    assert stage_label(None) == stage_label("watch") and len(STAGES) == 5


async def test_reminder_is_sent_once(db, bot, fake_session, fetcher, cfg):
    await repo.get_or_create_user(1, "u", "User", True)
    monitor = Monitor(bot, fetcher, cfg)
    await repo.add_favorite(1, "7", "Диван <угловой>", "https://www.avito.ru/x_7", 9000, None)
    fav = (await repo.list_favorites(1))[0]
    await repo.update_favorite(fav.id, remind_at=repo.utcnow() + timedelta(hours=1), note="Позвонить & спросить", stage="wrote")
    await monitor.send_reminders()
    assert not fake_session.sent()
    await repo.update_favorite(fav.id, remind_at=repo.utcnow() - timedelta(minutes=1))
    await monitor.send_reminders()
    await monitor.send_reminders()
    texts = fake_session.texts()
    assert len(texts) == 1 and "просили напомнить" in texts[0] and "Позвонить &amp; спросить" in texts[0] and "&lt;угловой&gt;" in texts[0]
    assert (await repo.get_favorite(1, fav.id)).remind_at is None


async def test_target_price(db, bot, fake_session, fetcher, cfg):
    """Обычное снижение — «подешевело», дошло до цели — «🎯», и цель снята."""
    await repo.get_or_create_user(1, "u", "User", True)
    s = await repo.create_search(1, "iPhone", URL, 300)
    monitor = Monitor(bot, fetcher, cfg)

    async def price(value: int) -> str:
        fake_session.clear()
        fetcher.pages[URL] = search_page([card("7", "iPhone 13", value, "Состояние хорошее")])
        assert (await monitor.check(await repo.get_search(s.id), manual=True)).ok
        return "\n".join(fake_session.texts())

    await price(50000)
    await repo.add_favorite(1, "7", "iPhone 13", "https://www.avito.ru/x_7", 50000, None)
    fav = (await repo.list_favorites(1))[0]
    await repo.update_favorite(fav.id, target_price=45000)
    assert "🎯" not in (text := await price(47000)) and "подешевело" in text
    assert "🎯" in (text := await price(44500)) and "45 000" in text and "−11%" in text
    assert (await repo.get_favorite(1, fav.id)).target_price is None
    assert await price(44500) == ""
    row = (await repo.known_items(s.id, ["7"]))["7"]
    history = await repo.price_history("7", row.first_seen, row.first_price, row.price)
    assert [p for _, p in history] == [50000, 47000, 44500]


# ------------------------------------------------------------------ рынок по дням

async def test_market_day_is_one_point_and_resets_with_new_url(db, bot, fetcher, cfg):
    await repo.get_or_create_user(1, "u", "User", True)
    s = await repo.create_search(1, "iPhone", URL, 300)
    monitor = Monitor(bot, fetcher, cfg)
    ads = [card(str(i), "iPhone 13 128 ГБ", 45000 + i * 1000, "Состояние хорошее") for i in range(8)]
    fetcher.pages[URL] = search_page([*ads, card("99", "Чехол для iPhone 13", 300, "Чехол")])
    await monitor.check(await repo.get_search(s.id), manual=True)
    await monitor.check(await repo.get_search(s.id), manual=True)
    days = await repo.market_days(s.id)
    assert len(days) == 1 and days[0].count == 8 and 45000 < days[0].low < days[0].median < days[0].high < 53000      # чехол цену не портит
    await repo.save_market_day(s.id, "2020-01-01", 1, 1, 1, 5)
    assert [d.day for d in await repo.market_days(s.id)][0] == "2020-01-01"
    await repo.update_search(s.id, url=URL + "&pmax=1", initialized=False)
    assert await repo.market_days(s.id) == []
    await repo.save_market_day(s.id, "2020-01-01", 1, 1, 1, 5)
    await repo.delete_search(s.id)
    assert await repo.market_days(s.id) == []


async def test_table_is_safe_for_excel(db, bot, fetcher, cfg):
    user = await repo.get_or_create_user(1, "u", "User", True)
    s = await repo.create_search(1, "Мой / поиск", URL, 300)
    monitor = Monitor(bot, fetcher, cfg)
    fetcher.pages[URL] = search_page([card("7", '=HYPERLINK("http://evil";"iPhone 13")', 45000, "Состояние хорошее"),
                                      card("8", "iPhone 13; синий", 46000)])
    await monitor.check(await repo.get_search(s.id), manual=True)
    raw = await A.export_csv(await repo.get_search(s.id), user, monitor)
    text = raw.decode("utf-8-sig")
    assert raw.startswith(b"\xef\xbb\xbf") and len(text.strip().splitlines()) == 3
    assert ';=HYPERLINK' not in text and ';"=HYPERLINK' not in text and '"iPhone 13; синий"' in text
    assert "/" not in A.csv_name(s) and A.csv_name(s).endswith(".csv")
