import asyncio

import pytest

from avitobot.avito.fetcher import Fetcher, FetchResult, ProxyPool, browser_proxy
from avitobot.avito.parser import BlockedError
from avitobot.runtime import parse_proxy_lines

from .fixtures import BLOCK_PAGE, card, drom_card, drom_page, search_page

OK = search_page([card("1", "iPhone", 100)])
DROM_OK = drom_page([drom_card("50000001", "Kia Rio, 2017", 900_000, ["1.6 л"])])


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


async def test_sites_have_separate_proxy_state():
    """Прокси, заблокированный Авито, продолжает работать с Дромом."""
    def http(proxy):
        return FetchResult(BLOCK_PAGE if proxy == "http://a:1" else OK, 200, "http")
    f, calls = make(mode="http", proxies=["http://a:1", "http://b:2"], http=http)
    assert await f.get("https://www.avito.ru/moskva") == OK      # a заблокирован на Авито
    calls.clear()

    def http_drom(proxy):
        return FetchResult(DROM_OK, 200, "http")
    f.http.fetch = lambda url, proxy: _rec(calls, proxy, http_drom(proxy))
    assert await f.get("https://auto.drom.ru/toyota/") == DROM_OK
    assert calls == [("http", "http://a:1")]                      # на Дроме «a» по-прежнему в строю
    assert any("⏳" in line for line in f.pool_summary()) and any(line.startswith("Дром") for line in f.pool_summary())


async def _rec(calls, proxy, result):
    calls.append(("http", proxy))
    return result


def test_detect_block_is_content_aware():
    from avitobot.avito.parser import detect_block
    normal = search_page([card("1", "iPhone", 100)]).replace("<head>", "<head><script src='/smartcaptcha.js'></script>")
    assert detect_block(normal, 200) is None                      # нормальная выдача со скриптом капчи
    assert detect_block(BLOCK_PAGE, 200)
    assert detect_block("<html><body>Пройдите проверку: captcha</body></html>", 200) == "Капча"
    assert detect_block(normal, 429) == "HTTP 429"


async def test_proxy_check_reports_both_sites():
    f, _ = make(http=lambda proxy: FetchResult(OK, 200, "http"))
    ok, note = await f.test_proxy(None)
    assert ok and "Авито ✅" in note and "Дром ✅" in note


async def test_impatient_caller_does_not_break_the_others():
    """Кнопка «🔍 Подробнее» отвалилась по таймауту — проверка, ждущая ту же страницу, должна её получить."""
    gate = asyncio.Event()
    f, _ = make(http=None)

    async def slow(url, proxy):
        await gate.wait()
        return FetchResult(OK, 200, "http")
    f.http.fetch = slow
    first = asyncio.create_task(f.get("u"))
    second = asyncio.create_task(f.get("u"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    first.cancel()
    gate.set()
    assert await second == OK and first.cancelled()
    assert await f.get("u") == OK and f.stats["requests"] == 1


async def test_server_error_is_not_an_empty_page():
    f, calls = make(mode="http", http=FetchResult("<html>502 Bad Gateway</html>", 502, "http"))
    with pytest.raises(ConnectionError, match="502"):
        await f.get("u")
    assert f.stats["ok"] == 0 and len(calls) == 2
    ok, note = await f.test_proxy(None, "https://www.avito.ru/")
    assert not ok and "502" in note


def test_proxy_formats():
    ok, bad = parse_proxy_lines("1.2.3.4:8000:user:p#ss/1\nhttp://u:p%40ss@host.ru:80/\nsocks5h://5.6.7.8:1080\n"
                                "1.2.3.4:99999\nhttp://мусор\nftp://1.1.1.1:80")
    assert ok == ["http://user:p%23ss%2F1@1.2.3.4:8000", "http://u:p%40ss@host.ru:80", "socks5h://5.6.7.8:1080"]
    assert bad == ["1.2.3.4:99999", "http://мусор", "ftp://1.1.1.1:80"]
    assert browser_proxy(ok[0]) == {"server": "http://1.2.3.4:8000", "username": "user", "password": "p#ss/1"}
    assert browser_proxy(ok[2]) == {"server": "socks5://5.6.7.8:1080"}
    assert ProxyPool.from_list(ok).states[0].label == "1.2.3.4:8000"        # пароль в статус не попадает
