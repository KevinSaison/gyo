"""HTTP transport that waits and retries when the model provider says 'too many requests'.

Some OpenRouter models allow only a few requests per minute (qwen3-235b: 18). Without this, a benchmark run
records dozens of "failures" that say nothing about the model. Retries are counted so the report can state them.
"""

from __future__ import annotations

import asyncio
import os
import time

try:  # openai 3.x and pydantic-ai 2.x use httpx2; older stacks use httpx
    import httpx2 as httpx
except ImportError:  # pragma: no cover
    import httpx

RETRY_STATUS = {429, 502, 503}
stats = {"retries": 0}


class PoliteTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport | None = None, *, max_attempts: int = 8,
                 min_interval: float | None = None, sleep=asyncio.sleep):
        self.inner = inner or httpx.AsyncHTTPTransport()
        self.max_attempts = max_attempts
        self.min_interval = float(os.getenv("MODEL_MIN_INTERVAL", "0")) if min_interval is None else min_interval
        self._sleep = sleep
        self._last = 0.0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        for attempt in range(1, self.max_attempts + 1):
            if self.min_interval:
                wait = self.min_interval - (time.monotonic() - self._last)
                if wait > 0:
                    await self._sleep(wait)
            self._last = time.monotonic()
            response = await self.inner.handle_async_request(request)
            if response.status_code not in RETRY_STATUS or attempt == self.max_attempts:
                return response
            await response.aclose()
            stats["retries"] += 1
            try:
                delay = float(response.headers.get("Retry-After", ""))
            except ValueError:
                delay = 0.0
            await self._sleep(min(max(delay, 5.0 * attempt), 60.0))
        raise RuntimeError("unreachable")

    async def aclose(self) -> None:
        await self.inner.aclose()


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=PoliteTransport(), timeout=httpx.Timeout(120.0, connect=15.0))
