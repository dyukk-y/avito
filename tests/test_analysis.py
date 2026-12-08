import pytest

from avitobot.analysis.price import compute_stats
from avitobot.analysis.questions import build_questions, compose_message, mask_to_selected, nice_offer
from avitobot.analysis.text import analyze, missing_info
from avitobot.avito.parser import Listing
from avitobot.monitor.filters import parse_price_range, parse_words, passes


def L(title, desc="", price=10000, url="https://www.avito.ru/moskva/telefony/x_4012345678", **kw):
    return Listing(item_id="4012345678", title=title, url=url, price=price, description=desc, **kw)


def keys(prepared, mask=None):
    items = mask_to_selected(prepared, mask) if mask is not None else prepared
    return [p.key for p in items]


def test_phone_without_condition_asks_condition_and_phone_specifics():
    l = L("iPhone 13 128 ГБ", "Продаю телефон", 45000)
    a = analyze(l)
    assert a.category == "phones"
    prepared, mask = build_questions(l, a)
    ks = keys(prepared)
    for k in ("actual", "condition", "battery", "repair", "lock"):
        assert k in ks
    selected = keys(prepared, mask)
    assert selected[0] == "actual"
    assert "condition" in selected  # состояние не указано — отмечено сразу
    assert {"view", "when"} <= set(selected)  # «можно посмотреть?» и «когда?» — всегда
    assert len(selected) == 5
    assert "состояние" in missing_info(a)


def test_condition_mentioned_switches_to_defects():
    l = L("iPhone 13", "Состояние идеальное, АКБ 89%, не ремонтировался, отвязан от iCloud", 45000)
    a = analyze(l)
    assert a.condition == "идеальное"
    ks = keys(build_questions(l, a)[0])
    assert "condition" not in ks
    assert "defects" in ks
    # про АКБ, ремонт и iCloud продавец написал — эти вопросы уходят вниз списка и не предвыбраны
    prepared, mask = build_questions(l, a)
    assert not {"battery", "repair", "lock"} & set(keys(prepared, mask))


def test_no_bargain_questions_when_price_is_final():
    l = L("Диван угловой", "Цена окончательная, без торга. Самовывоз", 15000,
          url="https://www.avito.ru/moskva/mebel_i_interer/divan_4012345678")
    prepared, _ = build_questions(l, analyze(l))
    assert "bargain" not in keys(prepared) and "offer" not in keys(prepared)


def test_offer_has_nice_price():
    assert nice_offer(45000) == 40500
    assert nice_offer(3990) == 3500
    assert nice_offer(1_250_000) == 1_120_000
    l = L("Велосипед", "", 12000, url="https://www.avito.ru/moskva/velosipedy/x_4012345678")
    prepared, _ = build_questions(l, analyze(l))
    offer = next(p for p in prepared if p.key == "offer")
    assert "10 500 ₽" in offer.text
    assert offer.label == "Предложить 10 тыс"


@pytest.mark.parametrize("url,title,expected", [
    ("https://www.avito.ru/moskva/avtomobili/bmw_4012345678", "BMW 3 серия, 2015", {"pts", "accidents", "legal"}),
    ("https://www.avito.ru/moskva/kvartiry/1-k_4012345678", "1-к. квартира, 35 м²", {"owner", "deposit", "view_flat"}),
    ("https://www.avito.ru/moskva/koshki/x_4012345678", "Котята британцы", {"age", "vaccines"}),
    ("https://www.avito.ru/moskva/odezhda_obuv_aksessuary/x_4012345678", "Куртка зимняя", {"measure", "condition"}),
])
def test_category_questions(url, title, expected):
    l = L(title, "", 10000, url=url)
    prepared, mask = build_questions(l, analyze(l))
    assert expected <= set(keys(prepared))
    assert "offer" not in keys(prepared) or analyze(l).category != "realty"


def test_red_flags():
    l = L("iPhone 14 Pro", "Нахожусь в другом городе, только доставка, предоплата 100%, пишите в WhatsApp", 20000)
    a = analyze(l, median_price=80000)
    text = " ".join(a.flags)
    assert "предоплат" in text.lower()
    assert "вне Авито" in text
    assert "вдвое ниже" in text
    assert len(a.flags) >= 4


def test_custom_templates_and_compose():
    l = L("iPhone 13 128 ГБ очень длинное название которое нужно обрезать в сообщении", "", 45000)
    prepared, mask = build_questions(l, analyze(l), custom=[(7, "Можно оплатить при получении?")])
    assert "u7" in keys(prepared)
    msg = compose_message(mask_to_selected(prepared, mask), l, signature="Алексей")
    assert msg.startswith("Здравствуйте! Пишу по объявлению «")
    assert "• Объявление ещё актуально?" in msg
    assert msg.endswith("Спасибо! Алексей")
    short = compose_message(mask_to_selected(prepared, 1), l, style="short")
    assert short == "Здравствуйте! Объявление ещё актуально?"


def test_question_list_is_deterministic():
    l = L("Samsung Galaxy S21", "", 20000)
    a = analyze(l)
    assert build_questions(l, a) == build_questions(l, analyze(l))
    prepared, _ = build_questions(l, a)
    assert len(prepared) <= 18


def test_price_stats():
    assert compute_stats([100, 200]) is None
    stats = compute_stats([10000, 11000, 12000, 12500, 13000, 14000, 15000, 16000, 1, 9_999_999])
    assert 12000 <= stats.median <= 13500
    diff, verdict = stats.verdict(7000)
    assert diff < -35 and "дешевле" in verdict
    assert stats.verdict(stats.median)[1] == "⚖️ рыночная цена"


def test_filters():
    assert parse_price_range("5000-20000") == (5000, 20000)
    assert parse_price_range("от 5 000") == (5000, None)
    assert parse_price_range("до 20к") == (None, 20000)
    assert parse_price_range("1.5м") == (None, 1_500_000)
    assert parse_price_range("30000-10000") == (10000, 30000)
    assert parse_price_range("-") == (None, None)
    with pytest.raises(ValueError):
        parse_price_range("abc")
    l = L("iPhone 13 Pro", "Экран разбит, на запчасти", 15000)
    assert passes(l, None, None, [], [])[0]
    assert not passes(l, 20000, None, [], [])[0]
    assert not passes(l, None, 10000, [], [])[0]
    assert passes(l, None, None, parse_words("iphone 12, iphone 13"), [])[0]
    assert not passes(l, None, None, parse_words("samsung"), [])[0]
    ok, why = passes(l, None, None, [], parse_words("копия, разбит"))
    assert not ok and "разбит" in why


def test_auto_flags_and_site_specific_hints():
    from avitobot.analysis.text import analyze
    from avitobot.avito.parser import Listing
    car = Listing(item_id="d1", title="Toyota Camry, 2016", url="https://auto.drom.ru/x/1.html", site="drom",
                  description="Дубликат ПТС, машина в залоге у банка, пишите в WhatsApp. Предоплата за бронь.")
    flags = analyze(car).flags
    assert any("дубликат" in f for f in flags) and any("реестре залогов" in f for f in flags)
    assert not any("вне Авито" in f for f in flags)            # на Дроме мессенджеры — норма
    assert any("до осмотра машины" in f for f in flags)
    phone = Listing(item_id="1", title="iPhone 13", url="https://www.avito.ru/moskva/telefony/iphone_1",
                    description="Пишите в WhatsApp, предоплата")
    pf = analyze(phone).flags
    assert any("вне Авито" in f for f in pf) and any("Авито Доставку" in f for f in pf)
