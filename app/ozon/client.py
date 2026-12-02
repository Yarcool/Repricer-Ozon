"""Async Ozon Seller API transport: rate limiting, retries with exponential backoff, error typing."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class OzonError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, path: str):
        super().__init__(f"Ozon {path} -> {status} {code}: {message}")
        self.status, self.code, self.message, self.path = status, code, message, path


class TokenBucket:
    """Simple async token bucket: `rate` requests per `per` seconds."""

    def __init__(self, rate: float, per: float = 1.0):
        self.capacity = max(1.0, rate)
        self.tokens = self.capacity
        self.fill_rate = rate / per
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.fill_rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.fill_rate)


class OzonClient:
    def __init__(
        self,
        client_id: str,
        api_key: str,
        base_url: str = "https://api-seller.ozon.ru",
        rps: float = 20.0,
        max_retries: int = 5,
        backoff_base: float = 1.0,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Client-Id": client_id, "Api-Key": api_key, "Content-Type": "application/json"},
            timeout=timeout,
            transport=transport,
        )
        self._limiter = TokenBucket(rps)
        # Per-path special limiters (e.g. analytics: 1 request per minute)
        self._path_limiters: dict[str, TokenBucket] = {"/v1/analytics/data": TokenBucket(1, 60)}
        self.max_retries = max_retries
        self.backoff_base = backoff_base

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> OzonClient:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    def _delay(self, attempt: int, resp: httpx.Response | None) -> float:
        if resp is not None:
            ra = resp.headers.get("Retry-After")
            if ra:
                try:
                    return min(float(ra), 120.0)
                except ValueError:
                    pass
        return self.backoff_base * (2**attempt) + random.uniform(0, self.backoff_base)

    async def request(self, method: str, path: str, json: dict | None = None) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            await self._limiter.acquire()
            if path in self._path_limiters:
                await self._path_limiters[path].acquire()
            resp: httpx.Response | None = None
            try:
                resp = await self._http.request(method, path, json=json)
            except (httpx.TransportError, httpx.TimeoutException) as e:
                last_exc = e
                log.warning("Ozon %s transport error (attempt %d): %s", path, attempt + 1, type(e).__name__)
            else:
                if resp.status_code < 400:
                    return resp.json() if resp.content else {}
                if resp.status_code not in RETRY_STATUSES:
                    raise self._error(resp, path)
                last_exc = self._error(resp, path)
                log.warning("Ozon %s -> %s (attempt %d)", path, resp.status_code, attempt + 1)
            if attempt < self.max_retries:
                await asyncio.sleep(self._delay(attempt, resp))
        assert last_exc is not None
        raise last_exc

    async def post(self, path: str, body: dict | None = None) -> dict[str, Any]:
        return await self.request("POST", path, json=body or {})

    async def get(self, path: str) -> dict[str, Any]:
        return await self.request("GET", path)

    @staticmethod
    def _error(resp: httpx.Response, path: str) -> OzonError:
        try:
            data = resp.json()
        except ValueError:
            data = {}
        code = str(data.get("code", resp.status_code))
        message = str(data.get("message", resp.text[:300]))
        return OzonError(resp.status_code, code, message, path)
