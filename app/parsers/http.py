"""HTTP-клиент для парсеров: таймауты, задержка между запросами, robots.txt.

Технические средства защиты не обходятся (раздел 2): при 403/429/капче
источник помечается как заблокированный, повторные «обходные» попытки не делаются.
"""
from __future__ import annotations

import asyncio
import logging
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

log = logging.getLogger(__name__)


class SourceBlockedError(Exception):
    """Источник отказал в доступе (403/429/капча) — не обходим, сообщаем администратору."""


class NotFoundError(Exception):
    pass


class RobotsDisallowedError(Exception):
    pass


_CAPTCHA_MARKERS = ("captcha", "cf-challenge", "challenge-platform", "ddos-guard", "are you a robot")


class PoliteHttpClient:
    def __init__(
        self,
        user_agent: str,
        delay_sec: float = 1.5,
        timeout_sec: float = 20.0,
        retries: int = 2,
        respect_robots: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.user_agent = user_agent
        self.delay_sec = delay_sec
        self.retries = retries
        self.respect_robots = respect_robots
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_sec),
            headers={"User-Agent": user_agent, "Accept-Language": "ru,en;q=0.8"},
            follow_redirects=True,
            transport=transport,
        )
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._lock = asyncio.Lock()
        self.requests_made = 0
        # Время последнего обращения к сайту: «завис» = давно нет запросов, а не «долго идёт проход»
        self.last_activity = time.monotonic()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _throttle(self, host: str) -> None:
        async with self._lock:
            last = self._last_request.get(host, 0.0)
            wait = self.delay_sec - (time.monotonic() - last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request[host] = time.monotonic()
            self.last_activity = self._last_request[host]

    async def _robots_for(self, url: str) -> RobotFileParser | None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        rp: RobotFileParser | None = RobotFileParser()
        try:
            await self._throttle(parts.netloc)
            resp = await self._client.get(origin + "/robots.txt")
            if resp.status_code == 200:
                rp.parse(resp.text.splitlines())
            elif resp.status_code in (401, 403):
                raise SourceBlockedError(f"robots.txt: HTTP {resp.status_code}")
            else:
                rp = None  # нет robots.txt — ограничений не задано
        except httpx.HTTPError as e:
            log.warning("robots.txt недоступен: %s", type(e).__name__)
            rp = None
        self._robots[origin] = rp
        return rp

    async def get_text(self, url: str) -> str:
        if self.respect_robots:
            rp = await self._robots_for(url)
            if rp is not None and not rp.can_fetch(self.user_agent, url):
                raise RobotsDisallowedError(url)
        host = urlsplit(url).netloc
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            await self._throttle(host)
            try:
                resp = await self._client.get(url)
                self.requests_made += 1
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_exc = e
                await asyncio.sleep(2 ** attempt)
                continue
            if resp.status_code in (404, 410):
                raise NotFoundError(url)
            if resp.status_code in (401, 403, 429):
                raise SourceBlockedError(f"HTTP {resp.status_code}")
            if resp.status_code >= 500:
                last_exc = httpx.HTTPStatusError(f"HTTP {resp.status_code}", request=resp.request, response=resp)
                await asyncio.sleep(2 ** attempt)
                continue
            text = resp.text
            low = text[:5000].lower()
            if any(m in low for m in _CAPTCHA_MARKERS) and "<form" in low:
                raise SourceBlockedError("captcha/challenge page")
            return text
        raise last_exc or RuntimeError("request failed")
