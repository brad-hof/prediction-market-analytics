"""Small client for Kalshi's public market-data API (no API key needed).

Handles the parts every request needs: a shared rate limit, retries with growing waits on
rate-limit (429) and server (5xx) errors, and cursor pagination.

A 429 only means "slow down", so the client keeps waiting on it for up to `rate_limit_patience`
seconds (10 minutes by default). Server and network errors still give up after `tries` attempts.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlparse

import requests

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
PAGE_SIZE = 1000

log = logging.getLogger(__name__)


class RateLimiter:
    """Allows at most one request every `min_interval` seconds, across all threads."""

    def __init__(self, min_interval: float, clock=time.monotonic, sleep=time.sleep):
        self.min_interval = min_interval
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            if self._next > now:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self.min_interval


class KalshiError(RuntimeError):
    pass


class KalshiClient:
    def __init__(
        self,
        base_url: str = BASE_URL,
        min_interval: float = 0.1,
        tries: int = 8,
        max_backoff: float = 60.0,
        rate_limit_patience: float = 600.0,
        timeout: tuple[float, float] = (10, 30),
        session_factory=requests.Session,
        sleep=time.sleep,
        auth: Callable[[str, str], dict[str, str]] | None = None,
    ):
        """`auth(method, path)` returns extra headers for a signed request (see pma.portfolio);
        market data needs none."""
        self.base_url = base_url.rstrip("/")
        self.limiter = RateLimiter(min_interval, sleep=sleep)
        self.tries, self.max_backoff, self.timeout = tries, max_backoff, timeout
        self.rate_limit_patience = rate_limit_patience
        self._session_factory, self._sleep = session_factory, sleep
        self._local = threading.local()  # one HTTP session per thread
        self.retries = 0  # requests retried so far (rate limits, server or network errors)
        self.auth = auth
        self._api_path = urlparse(self.base_url).path  # e.g. /trade-api/v2, part of what is signed

    def _session(self) -> requests.Session:
        if not hasattr(self._local, "s"):
            self._local.s = self._session_factory()
        return self._local.s

    def _backoff(self, attempt: int) -> float:
        self.retries += 1
        delay = min(self.max_backoff, 2**attempt)
        self._sleep(delay)
        return delay

    def get(self, path: str, params: dict | None = None, allow_404: bool = False) -> dict | None:
        """GET one endpoint. Returns the JSON body, or None for a 404 when allow_404 is set."""
        url = self.base_url + path
        errors = 0  # server or network failures: give up after self.tries
        limited, waited = 0, 0.0  # 429s: give up after waiting self.rate_limit_patience seconds
        while True:
            self.limiter.wait()
            headers = self.auth("GET", self._api_path + path) if self.auth else None
            try:
                r = self._session().get(url, params=params, timeout=self.timeout, headers=headers)
            except requests.RequestException as e:
                errors += 1
                log.warning("network error on %s (attempt %d): %s", path, errors, e)
                if errors >= self.tries:
                    raise KalshiError(f"gave up after {self.tries} tries: {path} {params}") from e
                self._local.s = self._session_factory()  # drop a possibly broken connection
                self._backoff(errors - 1)
                continue
            if r.status_code == 429:
                if waited >= self.rate_limit_patience:
                    raise KalshiError(
                        f"still rate-limited after waiting {waited:.0f}s: {path} {params}"
                    )
                log.warning("HTTP 429 on %s (waited %.0fs so far)", path, waited)
                waited += self._backoff(limited)
                limited += 1
                continue
            if r.status_code >= 500:
                errors += 1
                log.warning("HTTP %d on %s (attempt %d)", r.status_code, path, errors)
                if errors >= self.tries:
                    raise KalshiError(f"gave up after {self.tries} tries: {path} {params}")
                self._backoff(errors - 1)
                continue
            if r.status_code == 404 and allow_404:
                return None
            if r.status_code >= 400:
                raise KalshiError(f"HTTP {r.status_code} on {path} {params}: {r.text[:200]}")
            return r.json()

    def paginate(
        self, path: str, key: str, params: dict | None = None, page_size: int = PAGE_SIZE
    ) -> Iterator[dict[str, Any]]:
        """Yield every item under `key`, following Kalshi's cursor across pages."""
        cursor = None
        while True:
            p = dict(params or {}, limit=page_size)
            if cursor:
                p["cursor"] = cursor
            body = self.get(path, p) or {}
            yield from body.get(key) or []
            cursor = body.get("cursor")
            if not cursor:
                return

    def historical_cutoff(self) -> dict[str, dt.datetime]:
        """When Kalshi moves data to the /historical endpoints. Keys: market_settled_ts,
        trades_created_ts, and others; values are UTC datetimes."""
        body = self.get("/historical/cutoff") or {}
        return {k: parse_ts(v) for k, v in body.items() if isinstance(v, str)}


_FRACTION = re.compile(r"(\.\d{6})\d+")


def parse_ts(s: str) -> dt.datetime:
    """Parse Kalshi's ISO-8601 timestamps ('2026-12-13T19:02:44.0672Z') to aware UTC datetimes.
    Digits past microseconds are dropped, since Python datetimes stop at microseconds."""
    return dt.datetime.fromisoformat(_FRACTION.sub(r"\1", s)).astimezone(dt.UTC)


def to_unix(t: dt.datetime) -> int:
    return int(t.timestamp())
