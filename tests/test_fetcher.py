import pytest

from avitobot.avito.fetcher import Fetcher, FetchResult, ProxyPool
from avitobot.avito.parser import BlockedError

from .fixtures import BLOCK_PAGE, card, search_page

OK = search_page([card("1", "iPhone", 100)])


def make(mode="auto", proxies=None, http=None, browser=None):
    f = Fetcher(proxies or [], mode=mode, request_gap=0)
    calls = []

    async def http_fetch(url, proxy):
        calls.append(("http", proxy))
        return http(proxy) if callable(http) else http

    async def browser_fetch(url, proxy):
        calls.append(("browser", proxy))
        if isinstance(browser, Exception):
            f.browser.available = False
            raise browser
        return browser

    f.http.fetch = http_fetch
    f.browser.fetch = browser_fetch
    return f, calls


async def test_ok_and_cache():
    f, calls = make(http=FetchResult(OK, 200, "http"))
    assert await f.get("u") == OK
    assert await f.get("u") == OK
    assert len(calls) == 1 and f.stats["cache"] == 1


async def test_blocked_http_falls_back_to_browser():
    f, calls = make(http=FetchResult(BLOCK_PAGE, 200, "http"), browser=FetchResult(OK, 200, "browser"))
    assert await f.get("u") == OK
    assert [c[0] for c in calls] == ["http", "browser"]
    assert f.stats["blocked"] == 1


async def test_blocked_without_browser_raises_blocked():
    f, calls = make(http=FetchResult(BLOCK_PAGE, 200, "http"), browser=RuntimeError("no chromium"))
    with pytest.raises(BlockedError):
        await f.get("u")
    # браузер больше не пробуем, раз он недоступен
    with pytest.raises(BlockedError):
        await f.get("u2")
    assert [c[0] for c in calls].count("browser") == 1


async def test_proxy_rotation_and_cooldown():
    def http(proxy):
        return FetchResult(BLOCK_PAGE if proxy == "http://a:1" else OK, 200, "http")
    f, calls = make(mode="http", proxies=["http://a:1", "http://b:2"], http=http)
    assert await f.get("u") == OK
    assert [c[1] for c in calls] == ["http://a:1", "http://b:2"]
    calls.clear()
    assert await f.get("u2") == OK
    assert [c[1] for c in calls] == ["http://b:2"]  # заблокированный прокси «остывает»
    assert any("⏳" in line for line in f.pool.summary())


async def test_404_is_lookup_error():
    f, _ = make(http=FetchResult("<html>нет</html>", 404, "http"))
    with pytest.raises(LookupError):
        await f.get("u")


def test_pool_without_proxies_is_direct():
    pool = ProxyPool.from_list([])
    assert pool.acquire().url is None
