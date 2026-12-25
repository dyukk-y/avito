"""Загрузка страниц Авито и Дрома.

* HttpFetcher — curl_cffi с TLS-отпечатком настоящего Chrome: ~30 МБ памяти вместо ~400 МБ у браузера.
* BrowserFetcher — Chromium через Playwright (необязательная зависимость), когда http блокируют.
* ProxyPool — ротация прокси с «остыванием» заблокированных адресов.
* Fetcher — общий фасад: пауза между запросами, кэш одинаковых ссылок, авто-переключение на браузер.

Сайт ограничил доступ — фоновые проверки ждут (RestingError), пока не «остынет» хотя бы один адрес: повторы продлевают блокировку.
Человек, нажавший кнопку сам, пробует сразу.

У Авито и Дрома раздельные очереди и раздельное состояние прокси: блокировка прокси на Авито не мешает
ему работать с Дромом, а частые проверки Дрома не замедляют Авито.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse

from .parser import BlockedError, RestingError, detect_block, has_content

SITES = ("avito", "drom")
TEST_URLS = {"avito": "https://www.avito.ru/", "drom": "https://auto.drom.ru/"}
WAIT_SELECTOR = ('[data-marker="item"], [data-marker="item-view/title-info"], [data-ftid="bulls-list_bull"], '
                 '[data-ftid="bull_title"], h1')


log = logging.getLogger(__name__)
BROWSER_NEEDS = 700 << 20            # с меньшей памятью Chromium на настоящей странице уронил бы весь контейнер


def memory_limit() -> int | None:
    """Сколько памяти дал хостинг (cgroup v2 или v1). None — ограничения нет или его не видно."""
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            value = int(Path(path).read_text().strip())
        except (OSError, ValueError):                    # нет файла или «max»
            continue
        return value if value < 1 << 50 else None
    return None


def site_key(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return "drom" if host == "drom.ru" or host.endswith(".drom.ru") else "avito"


USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
]
# Остальные заголовки (и User-Agent) curl_cffi ставит сам — под ту версию Chrome, за которую себя выдаёт.
# Свой User-Agent поверх них давал бы «Chrome 130 с заголовками Chrome 14x».
BASE_HEADERS = {"Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.6,en;q=0.5"}


# --------------------------------------------------------------- прокси

@dataclass
class ProxyState:
    url: str | None            # None — прямое соединение
    ok: int = 0
    fails: int = 0
    blocks: int = 0
    cooldown_until: float = 0.0
    blocked: bool = False      # отдыхает из-за блокировки, а не из-за обрывов связи
    last_error: str = ""

    @property
    def label(self) -> str:
        if not self.url:
            return "без прокси"
        return self.url.rsplit("@", 1)[-1].split("://")[-1]                  # без логина и пароля

    @property
    def available(self) -> bool:
        return time.monotonic() >= self.cooldown_until


@dataclass
class ProxyPool:
    states: list[ProxyState] = field(default_factory=list)
    _idx: int = 0

    @classmethod
    def from_list(cls, proxies: list[str]) -> "ProxyPool":
        return cls([ProxyState(p) for p in proxies] or [ProxyState(None)])

    def acquire(self) -> ProxyState:
        n = len(self.states)
        for _ in range(n):
            state = self.states[self._idx % n]
            self._idx += 1
            if state.available:
                return state
        # все «остывают» — берём тот, что освободится раньше всех
        return min(self.states, key=lambda s: s.cooldown_until)

    @property
    def rest(self) -> float:
        """Сколько секунд сайт просил не беспокоить. 0 — есть свободный адрес."""
        first = min(self.states, key=lambda s: s.cooldown_until)
        return 0.0 if first.available or not any(s.blocked for s in self.states) else first.cooldown_until - time.monotonic()

    def report_ok(self, state: ProxyState) -> None:
        state.blocked = False
        state.ok += 1
        state.fails = 0
        state.cooldown_until = 0

    def report_block(self, state: ProxyState, reason: str) -> None:
        state.blocks += 1
        state.fails += 1
        state.blocked = True
        state.last_error = reason
        # 5 мин, 10, 20 … до 2 часов; единственный адрес заменить нечем — его пробуем хотя бы раз в полчаса
        delay = min(300 * 2 ** min(state.fails - 1, 6), 7200 if len(self.states) > 1 else 1800)
        state.cooldown_until = time.monotonic() + delay
        log.warning("Прокси %s заблокирован (%s), пауза %d c", state.label, reason, delay)

    def report_error(self, state: ProxyState, reason: str) -> None:
        state.fails += 1
        state.last_error = reason
        if state.fails >= 3:
            state.cooldown_until = time.monotonic() + min(60 * state.fails, 1800)

    def summary(self) -> list[str]:
        now = time.monotonic()
        out = []
        for s in self.states:
            status = "🟢" if s.available else f"⏳ {int((s.cooldown_until - now) // 60) + 1} мин"
            note = f" ({s.last_error})" if s.last_error and not s.available else ""
            out.append(f"{status} {s.label} — ок {s.ok}, блок {s.blocks}{note}")
        return out


# --------------------------------------------------------------- загрузчики

@dataclass
class FetchResult:
    html: str
    status: int
    via: str


class HttpFetcher:
    def __init__(self) -> None:
        self._sessions: dict[str | None, object] = {}

    async def _session(self, proxy: str | None):
        from curl_cffi.requests import AsyncSession  # ленивый импорт

        sess = self._sessions.get(proxy)
        if sess is None:
            sess = AsyncSession(impersonate="chrome", proxy=proxy, timeout=25, allow_redirects=True)
            self._sessions[proxy] = sess
        return sess

    async def fetch(self, url: str, proxy: str | None) -> FetchResult:
        sess = await self._session(proxy)
        resp = await sess.get(url, headers=BASE_HEADERS)  # type: ignore[attr-defined]
        return FetchResult(resp.text, resp.status_code, "http")

    async def reset(self, proxy: str | None) -> None:
        sess = self._sessions.pop(proxy, None)
        if sess is not None:
            try:
                await sess.close()  # type: ignore[attr-defined]
            except Exception:
                pass

    async def close(self) -> None:
        for proxy in list(self._sessions):
            await self.reset(proxy)


def browser_proxy(proxy: str) -> dict[str, str]:
    """Прокси в виде, который понимает Chromium: логин и пароль отдельно, без %-кодирования."""
    p = urlparse(proxy)
    scheme = {"socks5h": "socks5"}.get(p.scheme, p.scheme)
    out = {"server": f"{scheme}://{p.hostname}:{p.port}"}
    if p.username:
        out.update(username=unquote(p.username), password=unquote(p.password or ""))
    return out


class BrowserFetcher:
    """Chromium через Playwright. Браузер общий, контекст — новый на каждый запрос."""

    def __init__(self, executable: str | None, headless: bool = True) -> None:
        self.executable = executable or None
        self.headless = headless
        self._pw = None
        self._browser = None
        self._lock = asyncio.Lock()
        self.available: bool | None = None

    async def _ensure(self):
        if self._browser is not None:
            return self._browser
        async with self._lock:
            if self._browser is not None:
                return self._browser
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                self.available = False
                raise RuntimeError("Playwright не установлен (pip install playwright)") from None
            self._pw = await async_playwright().start()
            kwargs = {"headless": self.headless, "args": ["--no-sandbox", "--disable-dev-shm-usage",
                                                          "--disable-blink-features=AutomationControlled"]}
            if self.executable:
                kwargs["executable_path"] = self.executable
            try:
                self._browser = await self._pw.chromium.launch(**kwargs)
            except Exception:
                self.available = False
                await self._pw.stop()
                self._pw = None
                raise
            self.available = True
            return self._browser

    async def fetch(self, url: str, proxy: str | None) -> FetchResult:
        browser = await self._ensure()
        ctx_kwargs: dict = {"locale": "ru-RU", "timezone_id": "Europe/Moscow",
                            "user_agent": random.choice(USER_AGENTS),
                            "viewport": {"width": random.choice([1366, 1440, 1536, 1920]), "height": 900}}
        if proxy:
            ctx_kwargs["proxy"] = browser_proxy(proxy)
        context = await browser.new_context(**ctx_kwargs)
        await context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        try:
            page = await context.new_page()

            async def block_heavy(route):
                req = route.request
                if req.resource_type in {"image", "media", "font"} or any(
                        d in req.url for d in ("mc.yandex", "google-analytics", "top-fwz1.mail.ru", "yandex.ru/clck")):
                    await route.abort()
                else:
                    await route.continue_()

            await page.route("**/*", block_heavy)
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=40000)
            try:
                await page.wait_for_selector(WAIT_SELECTOR, timeout=12000)
            except Exception:
                await page.wait_for_timeout(2500)
            html = await page.content()
            return FetchResult(html, resp.status if resp else 200, "browser")
        finally:
            await context.close()

    async def close(self) -> None:
        try:
            if self._browser:
                await self._browser.close()
            if self._pw:
                await self._pw.stop()
        except Exception:
            pass
        self._browser = None
        self._pw = None


class Fetcher:
    def __init__(self, proxies: list[str], mode: str = "auto", request_gap: float = 4.0,
                 chromium_path: str | None = None, headless: bool = True, cache_ttl: float = 45.0) -> None:
        self.mode = mode if mode in {"http", "browser", "auto"} else "auto"
        self.pools = {site: ProxyPool.from_list(proxies) for site in SITES}
        self.http = HttpFetcher()
        self.browser = BrowserFetcher(chromium_path, headless)
        limit = memory_limit()
        self.roomy = limit is None or limit >= BROWSER_NEEDS      # хватит ли памяти на запасной браузер
        self.request_gap = request_gap
        self.cache_ttl = cache_ttl
        self._cache: dict[str, tuple[float, str]] = {}
        self.cache_room = 30_000_000 if self.roomy else 6_000_000      # знаков: страница Авито — 1–2,5 млн, в памяти вдвое больше
        self._gap_locks = {site: asyncio.Lock() for site in SITES}
        self._last_request = {site: 0.0 for site in SITES}
        self._inflight: dict[str, asyncio.Task[str]] = {}
        self.stats = {"requests": 0, "ok": 0, "blocked": 0, "errors": 0, "browser": 0, "cache": 0}
        self.last_error = ""
        self.last: dict[str, tuple[str, float]] = {}      # площадка → чем и за сколько секунд открылась последняя страница

    @property
    def pool(self) -> ProxyPool:
        """Пул Авито (для совместимости)."""
        return self.pools["avito"]

    def pool_summary(self) -> list[str]:
        if len(self.pools["avito"].states) == 1 and not self.pools["avito"].states[0].url:
            return [f"{'Авито' if site == 'avito' else 'Дром'}: {line}" for site in SITES
                    for line in self.pools[site].summary()]
        out = []
        for site in SITES:
            out.append(f"{'Авито' if site == 'avito' else 'Дром'}:")
            out.extend("  " + line for line in self.pools[site].summary())
        return out

    async def _wait_gap(self, site: str = "avito") -> None:
        async with self._gap_locks[site]:
            wait = self._last_request[site] + self.request_gap * random.uniform(0.8, 1.5) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request[site] = time.monotonic()

    async def get(self, url: str, use_cache: bool = True, patient: bool = False) -> str:
        """HTML страницы. Одинаковые ссылки от разных пользователей скачиваются один раз.

        patient — запрос может подождать: пока сайт просит паузу, не трогаем его, а сразу говорим, сколько осталось."""
        self._forget_old()
        cached = self._cache.get(url)
        if use_cache and cached:
            self.stats["cache"] += 1
            return cached[1]
        task = self._inflight.get(url)
        if task is None and patient and (rest := self.pools[site_key(url)].rest):
            raise RestingError(rest)
        if task is None:
            # отдельная задача: если тот, кто первым попросил страницу, устал ждать, остальные её всё равно получат
            task = asyncio.create_task(self._load(url))
            self._inflight[url] = task
            task.add_done_callback(lambda t: t.cancelled() or t.exception())   # чтобы не было «exception was never retrieved»
        return await asyncio.shield(task)

    async def _load(self, url: str) -> str:
        try:
            html = await self._get_uncached(url)
        finally:
            self._inflight.pop(url, None)
        self._forget_old()
        self._cache.pop(url, None)                        # свежая страница — в конец очереди
        self._cache[url] = (time.monotonic(), html)
        while len(self._cache) > 1 and sum(len(page) for _, page in self._cache.values()) > self.cache_room:
            self._cache.pop(next(iter(self._cache)))
        return html

    def _forget_old(self) -> None:
        """Страница нужна меньше минуты. Не выбрасывать их — значит за час съесть всю память."""
        border = time.monotonic() - self.cache_ttl
        for url in [u for u, (at, _) in self._cache.items() if at <= border]:
            del self._cache[url]

    async def _get_uncached(self, url: str) -> str:
        site = site_key(url)
        pool = self.pools[site]
        attempts = max(2, min(len(pool.states) + 1, 4))
        last: Exception | None = None
        blocked = ""
        refused: set[int] = set()                         # с каких адресов не пустили даже браузер
        for attempt in range(attempts):
            state = pool.acquire()
            use_browser = self.mode == "browser" or (
                self.mode == "auto" and attempt > 0 and self.roomy and self.browser.available is not False)
            if blocked and not state.available and (not use_browser or id(state) in refused):
                break                                     # с этого адреса только что не пустили, а другого нет
            await self._wait_gap(site)
            self.stats["requests"] += 1
            started = time.monotonic()
            try:
                if use_browser:
                    self.stats["browser"] += 1
                    result = await self.browser.fetch(url, state.url)
                else:
                    result = await self.http.fetch(url, state.url)
            except Exception as exc:  # сеть, таймаут, браузер не запустился
                self.stats["errors"] += 1
                reason = f"{type(exc).__name__}: {str(exc)[:150]}"
                self.last_error = reason
                pool.report_error(state, reason)
                if not use_browser:
                    await self.http.reset(state.url)
                last = exc
                continue
            if result.status in (404, 410):
                pool.report_ok(state)
                raise LookupError("Страница не найдена (404) — объявление снято или ссылка неверна")
            if result.status >= 500:                      # сбой сайта или прокси — не «пустая выдача»
                self.stats["errors"] += 1
                self.last_error = f"HTTP {result.status} ({state.label}, {result.via})"
                pool.report_error(state, f"HTTP {result.status}")
                last = ConnectionError(self.last_error)
                continue
            # браузер сам проходит проверку «вы не робот»: код ответа ещё от неё, а страница уже настоящая
            passed = result.via == "browser" and has_content(result.html)
            reason = None if passed else detect_block(result.html, result.status)
            if reason:
                self.stats["blocked"] += 1
                self.last_error = f"{'Дром' if site == 'drom' else 'Авито'}: {reason} ({state.label}, {result.via})"
                pool.report_block(state, reason)
                await self.http.reset(state.url)
                last = BlockedError(reason)
                blocked = reason
                if use_browser:
                    refused.add(id(state))
                continue
            if result.status >= 400 and not passed:
                self.stats["errors"] += 1
                self.last_error = f"HTTP {result.status} ({state.label}, {result.via})"
                pool.report_error(state, f"HTTP {result.status}")
                last = ConnectionError(self.last_error)
                continue
            pool.report_ok(state)
            self.stats["ok"] += 1
            self.last[site] = (result.via, time.monotonic() - started)
            return result.html
        if isinstance(last, BlockedError):
            raise last
        if blocked:
            raise BlockedError(blocked)
        raise ConnectionError(self.last_error or "не удалось загрузить страницу") from last

    def set_proxies(self, proxies: list[str]) -> None:
        """Новый список прокси из настроек бота — без перезапуска."""
        self.pools = {site: ProxyPool.from_list(proxies) for site in SITES}
        self._cache.clear()

    def set_mode(self, mode: str) -> None:
        if mode in {"http", "browser", "auto"}:
            self.mode = mode
            if mode != "http":
                self.browser.available = None  # дать браузеру ещё шанс

    async def test_proxy(self, proxy: str | None, url: str | None = None) -> tuple[bool, str]:
        """Проверка прокси сразу на Авито и Дроме: (работает хоть где-то?, пояснение по площадкам)."""
        targets = {site_key(url): url} if url else TEST_URLS
        results = await asyncio.gather(*(self._test_one(proxy, u) for u in targets.values()))
        parts = [f"{'Авито' if site == 'avito' else 'Дром'} {'✅' if ok else '❌'} {note}"
                 for site, (ok, note) in zip(targets, results, strict=True)]
        return any(ok for ok, _ in results), " · ".join(parts)

    async def _test_one(self, proxy: str | None, url: str) -> tuple[bool, str]:
        start = time.monotonic()
        try:
            result = await asyncio.wait_for(self.http.fetch(url, proxy), timeout=30)
        except Exception as exc:
            await self.http.reset(proxy)
            return False, f"нет соединения ({type(exc).__name__})"
        ms = int((time.monotonic() - start) * 1000)
        reason = detect_block(result.html, result.status)
        if reason:
            return False, f"блокирует: {reason}"
        if result.status >= 400:
            return False, f"ответ HTTP {result.status}"
        return True, f"{ms} мс"

    async def close(self) -> None:
        tasks = list(self._inflight.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.http.close()
        await self.browser.close()
