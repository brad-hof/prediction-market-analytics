"""A fake Kalshi API for tests: no network, scripted responses, and a log of every request."""

from __future__ import annotations

from collections.abc import Callable

import requests


class FakeResponse:
    def __init__(self, status: int = 200, body: dict | None = None):
        self.status_code, self._body, self.text = status, body or {}, str(body)

    def json(self) -> dict:
        return self._body


class FakeSession:
    """Calls `handler(path, params)` for each GET. The handler returns a FakeResponse,
    a dict (sent as a 200), or raises requests.RequestException."""

    def __init__(self, handler: Callable, base: str, calls: list, headers: list | None = None):
        self.handler, self.base, self.calls = handler, base, calls
        self.headers = headers if headers is not None else []

    def get(self, url, params=None, timeout=None, headers=None):
        path = url[len(self.base):]
        self.calls.append((path, dict(params or {})))
        self.headers.append(headers)
        out = self.handler(path, dict(params or {}))
        return out if isinstance(out, FakeResponse) else FakeResponse(200, out)


def fake_client(handler: Callable, **kw):
    from pma.kalshi import BASE_URL, KalshiClient

    calls: list = []
    client = KalshiClient(
        session_factory=lambda: FakeSession(handler, BASE_URL, calls),
        sleep=lambda s: None,
        min_interval=0,
        **kw,
    )
    return client, calls


NetworkError = requests.ConnectionError
