"""Сквозные сценарии: апдейты Telegram → обработчики → ответы бота (Telegram и Авито подменены)."""
from datetime import datetime
from itertools import count

import pytest
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from avitobot.app import build_dispatcher
from avitobot.bot.callbacks import QCB
from avitobot.config import Settings
from avitobot.db import repo
from avitobot.monitor.service import Monitor

from .fixtures import ITEM_PAGE, card, search_page

_ids = count(1)
TG_USER = User(id=1, is_bot=False, first_name="Яков", username="yakov")


def msg_update(text: str, user: User = TG_USER) -> Update:
    return Update(update_id=next(_ids), message=Message(
        message_id=next(_ids), date=datetime.now(), chat=Chat(id=user.id, type="private"), from_user=user, text=text))


def cb_update(data: str, user: User = TG_USER, text: str = "") -> Update:
    message = Message(message_id=next(_ids), date=datetime.now(), chat=Chat(id=user.id, type="private"),
                      from_user=User(id=42, is_bot=True, first_name="Bot"), text=text or "x")
    return Update(update_id=next(_ids), callback_query=CallbackQuery(
        id=str(next(_ids)), from_user=user, chat_instance="ci", message=message, data=data))


@pytest.fixture
async def env(db, bot, fake_session, fetcher, cfg):
    monitor = Monitor(bot, fetcher, cfg)
    dp = build_dispatcher(cfg, monitor)

    async def send(update: Update):
        await dp.feed_update(bot, update)
        return fake_session
    return send, fake_session, fetcher, monitor


def buttons(params) -> list[dict]:
    return [b for row in params["reply_markup"]["inline_keyboard"] for b in row]


async def test_start_and_add_search_by_link(env):
    send, s, fetcher, monitor = env
    await send(msg_update("/start"))
    assert "Авито + Дром монитор" in s.texts()[0]
    assert "владелец" in s.texts()[1]  # первый пользователь — владелец, без всяких настроек
    s.clear()
    await send(msg_update("Смотри https://www.avito.ru/moskva/telefony?q=iphone&context=abc"))
    texts = s.texts()
    assert "добавлен" in texts[0]
    card_params = s.sent("SendMessage")[1]
    assert any(b.get("url") == "https://www.avito.ru/moskva/telefony?q=iphone&s=104" for b in buttons(card_params))
    searches = await repo.list_searches(1)
    assert len(searches) == 1 and searches[0].name == "iphone · Москва"

    # дубликат не создаётся
    s.clear()
    await send(msg_update("https://www.avito.ru/moskva/telefony?q=iphone"))
    assert "уже есть" in s.texts()[0]
    assert await repo.count_searches(1) == 1


async def test_search_card_editing(env):
    send, s, fetcher, monitor = env
    await send(msg_update("https://www.avito.ru/moskva/telefony?q=iphone"))
    sid = (await repo.list_searches(1))[0].id

    await send(cb_update(f"se:price:{sid}:0"))
    await send(msg_update("10к-50000"))
    await send(cb_update(f"se:words_out:{sid}:0"))
    await send(msg_update("Копия, разбит"))
    await send(cb_update(f"se:setint:{sid}:600"))
    await send(cb_update(f"se:market:{sid}:0"))
    await send(cb_update(f"se:toggle:{sid}:0"))
    found = await repo.get_search(sid)
    assert (found.min_price, found.max_price) == (10000, 50000)
    assert found.exclude_words == "копия, разбит"
    assert found.interval == 600 and found.below_market == 10 and not found.is_active

    # чужой пользователь не может трогать поиск
    other = User(id=2, is_bot=False, first_name="Чужой")
    s.clear()
    await send(cb_update(f"se:delok:{sid}:0", user=other))
    assert await repo.get_search(sid) is not None
    await send(cb_update(f"se:delok:{sid}:0"))
    assert await repo.get_search(sid) is None


async def test_questions_flow_from_card(env):
    send, s, fetcher, monitor = env
    url = "https://www.avito.ru/moskva/telefony?q=iphone&s=104"
    await send(msg_update(url))
    sid = (await repo.list_searches(1))[0].id
    fetcher.pages[url] = search_page([card("1", "iPhone 12", 30000)])
    await monitor.check(await repo.get_search(sid))
    fetcher.pages[url] = search_page([card("4012345678", "iPhone 13, 128 ГБ", 45000, slug="iphone_13"),
                                      card("1", "iPhone 12", 30000)])
    await monitor.check(await repo.get_search(sid))
    item_card = s.sent("SendPhoto")[-1]
    q_btn = next(b for b in buttons(item_card) if b["text"] == "💬 Вопросы продавцу")

    # при нажатии бот догружает страницу объявления, чтобы точнее подобрать вопросы
    fetcher.pages["https://www.avito.ru/moskva/telefony/iphone_13_4012345678"] = ITEM_PAGE
    s.clear()
    await send(cb_update(q_btn["callback_data"]))
    menu = s.sent("SendMessage")[-1]
    assert "Вопросы продавцу" in menu["text"]
    labels = [b["text"] for b in buttons(menu)]
    assert "✅ Актуально?" in labels and "✅ Можно посмотреть?" in labels and "✅ Когда удобно?" in labels
    # в описании «пользовался аккуратно» — про состояние сказано, вместо него спросим про нюансы
    assert "✅ Ёмкость АКБ?" in labels and any("Дефекты" in lbl for lbl in labels)
    assert not any("Состояние?" in lbl for lbl in labels)
    assert any(lbl.startswith("▫️ Отвязан") for lbl in labels)
    item = (await repo.get_item(int(q_btn["callback_data"].split(":")[2])))[0]
    assert item.is_full and "коробка" in item.description

    # переключаем вопрос и собираем сообщение
    toggle = next(b for b in buttons(menu) if b["text"].startswith("▫️ Отвязан"))
    s.clear()
    await send(cb_update(toggle["callback_data"]))
    edited = s.sent("EditMessageText")[-1]
    done = next(b for b in buttons(edited) if b["text"].startswith("✅ Собрать"))
    s.clear()
    await send(cb_update(done["callback_data"]))
    result = s.sent("EditMessageText")[-1]
    assert "Готовое сообщение продавцу" in result["text"]
    assert "iCloud" in result["text"] and "Можно ли посмотреть вживую" in result["text"]
    # длинное сообщение — в блоке <pre> (в Telegram копируется касанием), кнопка копирования — если ≤256 символов
    assert "<pre>" in result["text"]
    data = QCB.unpack(done["callback_data"])
    s.clear()
    await send(cb_update(QCB(pk=data.pk, mask=0b1, op="done").pack()))  # только «Актуально?»
    result = s.sent("EditMessageText")[-1]
    copy_buttons = [b for b in buttons(result) if b.get("copy_text")]
    assert copy_buttons and copy_buttons[0]["copy_text"]["text"].startswith("Здравствуйте! Пишу по объявлению")

    # короткий вариант
    shorter = next(b for b in buttons(result) if b["text"] == "✂️ Короче")
    s.clear()
    await send(cb_update(shorter["callback_data"]))
    short = s.sent("EditMessageText")[-1]
    copy_text = next(b for b in buttons(short) if b.get("copy_text"))["copy_text"]["text"]
    assert copy_text == "Здравствуйте! Объявление ещё актуально?"

    # быстрые фразы — каждая кнопка копирует одну фразу
    s.clear()
    await send(cb_update(QCB(pk=data.pk, mask=data.mask, op="quick").pack()))
    quick = s.sent("EditMessageText")[-1]
    assert all(b["copy_text"]["text"].startswith("Здравствуйте!") for b in buttons(quick) if b.get("copy_text"))

    # избранное
    fav_btn = next(b for b in buttons(item_card) if b["text"] == "⭐ В избранное")
    await send(cb_update(fav_btn["callback_data"]))
    favs = await repo.list_favorites(1)
    assert len(favs) == 1 and favs[0].item_id == "4012345678"


async def test_analyze_item_link(env):
    send, s, fetcher, monitor = env
    url = "https://www.avito.ru/moskva/telefony/iphone_13_4012345678"
    fetcher.pages[url] = ITEM_PAGE
    await send(msg_update(f"{url}?utm_source=share"))
    texts = s.texts()
    full = next(t for t in texts if t.startswith("🔍"))
    assert "Характеристики" in full and "Встроенная память: 128 ГБ" in full
    assert "Продавец не написал про" in full
    assert any("Вопросы продавцу" in t for t in texts)
    # ссылки не превращаются в поиск и не попадают в список поисков
    assert await repo.count_searches(1) == 0


async def test_item_link_works_even_when_blocked(env):
    send, s, fetcher, monitor = env
    from avitobot.avito.parser import BlockedError
    fetcher.error = BlockedError("Доступ ограничен")
    await send(msg_update("https://www.avito.ru/moskva/avtomobili/toyota_camry_2018_4012345679"))
    texts = s.texts()
    assert any("ограничил доступ" in t for t in texts)
    menu = next(p for p in s.sent("SendMessage") if "Вопросы продавцу" in p["text"])
    labels = [b["text"] for b in buttons(menu)]
    assert any("ПТС" in lbl for lbl in labels)  # категория понятна по ссылке


async def test_settings_and_templates(env):
    send, s, fetcher, monitor = env
    await send(msg_update("/settings"))
    await send(cb_update("st:quiet:0"))
    await send(cb_update("st:style:0"))
    await send(cb_update("st:sign:0"))
    await send(msg_update("Яков"))
    await send(cb_update("st:tpladd:0"))
    await send(msg_update("Отправите СДЭКом в Казань?"))
    user = await repo.get_user(1)
    assert (user.quiet_from, user.quiet_to) == (23, 8)
    assert user.msg_style == "short" and user.signature == "Яков"
    assert [t.text for t in await repo.list_templates(1)] == ["Отправите СДЭКом в Казань?"]


async def test_private_mode(db, bot, fake_session, fetcher, tmp_path):
    cfg = Settings(BOT_TOKEN="42:TEST", DATA_DIR=str(tmp_path), ADMIN_IDS="1", _env_file=None)
    dp = build_dispatcher(cfg, Monitor(bot, fetcher, cfg))
    stranger = User(id=5, is_bot=False, first_name="Гость")
    await dp.feed_update(bot, msg_update("/start", user=stranger))
    texts = fake_session.texts()
    assert "закрытый бот" in texts[0]
    assert any("Заявка на доступ" in t for t in texts)  # админ получил уведомление
    allow = next(p for p in fake_session.sent("SendMessage") if p["chat_id"] == 1)
    fake_session.clear()
    await dp.feed_update(bot, cb_update(buttons(allow)[0]["callback_data"], user=TG_USER))
    fake_session.clear()
    await dp.feed_update(bot, msg_update("/start", user=stranger))
    assert "Авито + Дром монитор" in fake_session.texts()[0]


async def test_check_now_status_full_and_favorites(env):
    send, s, fetcher, monitor = env
    url = "https://www.avito.ru/moskva/telefony?q=iphone&s=104"
    await send(msg_update(url))
    sid = (await repo.list_searches(1))[0].id
    fetcher.pages[url] = search_page([card("4012345678", "iPhone 13", 45000, slug="iphone_13")])
    s.clear()
    await send(cb_update(f"se:check:{sid}:0"))
    assert any("Запомнил 1 объявлений" in t for t in s.texts())

    s.clear()
    await send(msg_update("📊 Статус"))
    assert "iphone · Москва" in s.texts()[0] and "в выдаче 1" in s.texts()[0]

    item = (await repo.known_items(sid, ["4012345678"]))["4012345678"]
    fetcher.pages["https://www.avito.ru/moskva/telefony/iphone_13_4012345678"] = ITEM_PAGE
    s.clear()
    await send(cb_update(f"it:full:{item.id}"))
    full = s.sent("SendMessage")[-1]["text"]
    assert full.startswith("🔍") and "Иван · Частное лицо · рейтинг 4,9" in full

    await send(cb_update(f"it:fav:{item.id}"))
    s.clear()
    await send(msg_update("⭐ Избранное"))
    fav_msg = s.sent("SendMessage")[-1]
    assert "iPhone 13, 128 ГБ" in fav_msg["text"]
    fav = (await repo.list_favorites(1))[0]
    await send(cb_update(buttons(fav_msg)[0]["callback_data"]))              # номер → карточка сделки
    assert "Присматриваюсь" in s.texts()[-1]
    await send(cb_update(f"dl:stage:{fav.id}:wrote"))
    assert (await repo.get_favorite(1, fav.id)).stage == "wrote" and "Этап: <b>✉️ Написал" in s.texts()[-1]
    await send(cb_update(f"dl:del:{fav.id}:"))
    assert await repo.list_favorites(1) == []

    await send(cb_update(f"it:hide:{item.id}"))
    assert await repo.hidden_ids(1, ["4012345678"]) == {"4012345678"}
