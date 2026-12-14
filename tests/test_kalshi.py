import datetime as dt

import pytest

from pma.kalshi import KalshiError, RateLimiter, parse_ts
from tests.fakes import FakeResponse, NetworkError, fake_client


def test_paginate_follows_cursor():
    pages = {None: ([1, 2], "c1"), "c1": ([3], "c2"), "c2": ([4], None)}

    def handler(path, params):
        items, nxt = pages[params.get("cursor")]
        return {"things": [{"n": i} for i in items], "cursor": nxt}

    client, calls = fake_client(handler)
    assert [x["n"] for x in client.paginate("/x", "things", {"a": 1})] == [1, 2, 3, 4]
    assert len(calls) == 3
    assert all(p["limit"] == 1000 and p["a"] == 1 for _, p in calls)


def test_retries_rate_limit_and_server_errors_then_succeeds():
    replies = iter([FakeResponse(429), FakeResponse(503), {"ok": True}])
    client, calls = fake_client(lambda path, params: next(replies))
    assert client.get("/x") == {"ok": True}
    assert len(calls) == 3 and client.retries == 2


def test_retries_network_errors():
    state = {"n": 0}

    def handler(path, params):
        state["n"] += 1
        if state["n"] == 1:
            raise NetworkError("reset")
        return {"ok": True}

    client, _ = fake_client(handler)
    assert client.get("/x") == {"ok": True}


def test_gives_up_after_max_tries():
    client, calls = fake_client(lambda path, params: FakeResponse(500), tries=3)
    with pytest.raises(KalshiError, match="gave up"):
        client.get("/x")
    assert len(calls) == 3


def test_keeps_waiting_on_rate_limits_past_max_tries():
    replies = iter([FakeResponse(429)] * 12 + [{"ok": True}])
    client, calls = fake_client(lambda path, params: next(replies), tries=3)
    assert client.get("/x") == {"ok": True}
    assert len(calls) == 13 and client.retries == 12


def test_gives_up_on_rate_limits_after_patience():
    slept = []
    client, _ = fake_client(lambda path, params: FakeResponse(429), rate_limit_patience=600)
    client._sleep = slept.append
    with pytest.raises(KalshiError, match="still rate-limited"):
        client.get("/x")
    assert sum(slept) >= 600 and sum(slept[:-1]) < 600  # waits 1, 2, 4 ... 60 s, about 10 min
    assert max(slept) == 60


def test_404_is_none_only_when_allowed():
    client, _ = fake_client(lambda path, params: FakeResponse(404))
    assert client.get("/x", allow_404=True) is None
    with pytest.raises(KalshiError, match="404"):
        client.get("/x")


def test_other_client_errors_are_not_retried():
    client, calls = fake_client(lambda path, params: FakeResponse(400))
    with pytest.raises(KalshiError):
        client.get("/x")
    assert len(calls) == 1


def test_rate_limiter_spaces_requests():
    now, slept = [0.0], []

    def sleep(s):
        slept.append(s)
        now[0] += s

    rl = RateLimiter(0.1, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        rl.wait()
    assert slept == pytest.approx([0.1, 0.1])


def test_parse_ts_handles_kalshi_formats():
    want = dt.datetime(2026, 12, 13, 19, 2, 44, 67200, tzinfo=dt.UTC)
    assert parse_ts("2026-12-13T19:02:44.0672Z") == want
    assert parse_ts("2026-12-13T19:02:44Z") == want.replace(microsecond=0)
    assert parse_ts("2026-12-13T19:02:44.067200123Z") == want  # nanoseconds trimmed
