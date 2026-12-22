"""Качество фильтров на размеченных примерах: нормальные объявления не теряем, шлак не пропускаем."""
import pytest

from avitobot.analysis import junk as J
from avitobot.avito.parser import Listing

from . import corpus as C


def verdict(title: str, desc: str, price: int | None, site: str, ctx: J.JunkContext, specs: str = "") -> str:
    l = Listing("1", title, "https://x", price, description=desc, image_url="https://img", site=site, specs=specs)
    return J.junk_reason(l, J.preset(site, "strict"), ctx)


def _phone(ex):
    return verdict(*ex, "avito", J.JunkContext(site="avito", query=C.PHONE_Q, median=C.PHONE_MEDIAN))


def _car(ex):
    return verdict(*ex, "drom", J.JunkContext(site="drom", median=C.CAR_MEDIAN, is_auto=True), C.CAR_SPECS)


@pytest.mark.parametrize("ex", C.PHONE_KEEP, ids=lambda e: e[0][:30])
def test_normal_phones_pass(ex):
    assert _phone(ex) == ""


@pytest.mark.parametrize("ex", C.PHONE_JUNK, ids=lambda e: e[0][:30])
def test_junk_phones_caught(ex):
    assert _phone(ex) != ""


@pytest.mark.parametrize("ex", C.CAR_KEEP, ids=lambda e: e[1][:30])
def test_normal_cars_pass(ex):
    assert _car(ex) == ""


@pytest.mark.parametrize("ex", C.CAR_JUNK, ids=lambda e: e[1][:30])
def test_junk_cars_caught(ex):
    assert _car(ex) != ""


@pytest.mark.parametrize(("query", "title", "ok"), C.RELEVANCE)
def test_query_matches_title(query, title, ok):
    assert J.off_topic(title, query) is not ok


@pytest.mark.parametrize("ex", C.HOLDOUT, ids=lambda e: e[2][:30])
def test_other_goods(ex):
    query, is_auto, title, desc, price, median, junk = ex
    site = "drom" if is_auto and not query else "avito"
    ctx = J.JunkContext(site=site, query=query, median=median, is_auto=is_auto)
    assert bool(verdict(title, desc, price, site, ctx)) is junk
