from __future__ import annotations

import datetime
import email.utils
import http.client
import importlib.util
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest


def _load_helper():
    script_path = (
        Path(__file__).resolve().parents[2]
        / "skills"
        / "myglico"
        / "scripts"
        / "myglico_mcp.py"
    )
    spec = importlib.util.spec_from_file_location("myglico_mcp", script_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["myglico_mcp"] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class FakeClock:
    def __init__(self, start: float = 0.0):
        self.now = start
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_connect_wait_cadence_5s_then_10s_and_timeout(monkeypatch):
    mod = _load_helper()
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")
    monkeypatch.setenv("MYGLICO_TOKEN", "myglico_pat_" + "A" * 43)

    def always_401():
        raise mod.MyGlicoError("MyGlico request failed with HTTP 401", status=401)

    monkeypatch.setattr(client, "connect_check", always_401)

    rc, result = client.connect_wait(
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert rc == mod.EXIT_TIMEOUT == 2
    assert result["connected"] is False
    assert result["status"] == "timeout"
    assert "connect-start" in result["message"]
    assert sum(clock.sleeps) == pytest.approx(900.0)
    # First 120s at 5s intervals = 24 sleeps; remaining 780s at 10s = 78 sleeps.
    assert clock.sleeps[:24] == [5.0] * 24
    assert clock.sleeps[24:] == [10.0] * 78


def test_connect_wait_stops_immediately_on_connect_and_hides_token(monkeypatch, capsys):
    mod = _load_helper()
    clock = FakeClock()
    secret_token = "myglico_pat_" + "Z" * 43
    monkeypatch.setenv("MYGLICO_TOKEN", secret_token)
    monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    monkeypatch.setattr(mod.time, "monotonic", clock.monotonic)

    calls = {"check": 0}

    def fake_connect_check(self):
        calls["check"] += 1
        if calls["check"] < 3:
            raise mod.MyGlicoError("MyGlico request failed with HTTP 401", status=401)
        return {"active": True}

    def fake_call_tool(self, name, arguments):
        assert name == "myglico_me"
        return {
            "service": "myglico",
            "patient": {"id": "p1", "name": "Maria Silva", "timezone": "America/Sao_Paulo"},
            "token": {"name": "assistant", "token_prefix": "myglico_pat_ZZZZ", "expires_at": "2026-12-18T00:00:00Z"},
            "scopes": ["glucose:read", "glucose:write", "report:read"],
        }

    monkeypatch.setattr(mod.Client, "connect_check", fake_connect_check)
    monkeypatch.setattr(mod.Client, "call_tool", fake_call_tool)

    rc = mod.main(["--auth", "env", "connect-wait"])
    captured = capsys.readouterr()

    assert rc == 0
    assert secret_token not in captured.out
    assert secret_token not in captured.err
    payload = json.loads(captured.out)
    assert payload == {
        "connected": True,
        "status": "connected",
        "patient": {"name": "Maria Silva", "timezone": "America/Sao_Paulo"},
        "timezone": "America/Sao_Paulo",
        "expires_at": "2026-12-18T00:00:00Z",
        "scopes": ["glucose:read", "glucose:write", "report:read"],
    }
    assert clock.sleeps == [5.0, 5.0]


def test_connect_wait_continues_on_not_connected_variants(monkeypatch):
    mod = _load_helper()
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")

    responses = iter([
        {"active": False},
        mod.MyGlicoError("MyGlico is not connected yet", status=None),
        {"active": True},
    ])

    def fake_check():
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(client, "connect_check", fake_check)
    monkeypatch.setattr(
        client,
        "call_tool",
        lambda name, args: {
            "patient": {"name": "Joao", "timezone": "UTC"},
            "token": {"expires_at": None},
            "scopes": ["glucose:read"],
        },
    )

    rc, result = client.connect_wait(sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)

    assert rc == 0
    assert result["connected"] is True
    assert result["patient"]["name"] == "Joao"
    assert clock.sleeps == [5.0, 5.0]


def test_connect_wait_429_respects_retry_after_and_backoff(monkeypatch):
    mod = _load_helper()
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")

    events = iter([
        mod.MyGlicoError("HTTP 429", status=429, retry_after=25.0),
        mod.MyGlicoError("HTTP 429", status=429),
        mod.MyGlicoError("HTTP 429", status=429),
        mod.MyGlicoError("HTTP 429", status=429),
        mod.MyGlicoError("HTTP 429", status=429),
        mod.MyGlicoError("HTTP 401", status=401),
        {"active": True},
    ])

    def fake_check():
        item = next(events)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(client, "connect_check", fake_check)
    monkeypatch.setattr(
        client,
        "call_tool",
        lambda name, args: {
            "patient": {"name": "Ana", "timezone": "America/Sao_Paulo"},
            "token": {},
            "scopes": [],
        },
    )

    rc, result = client.connect_wait(
        fast_interval=5.0,
        slow_interval=10.0,
        fast_window=300.0,
        timeout=900.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert rc == 0
    assert result["connected"] is True
    # 1st 429: Retry-After=25 -> 25s
    # Next 429s without Retry-After: 5*2^2=20, 5*2^3=40, 5*2^4=80->60, 5*2^5=160->60
    # Wait: consecutive_429 was 1 on first 429, then 2, 3, 4, 5!
    # Then 401 resets consecutive_429 and sleeps 5s.
    assert clock.sleeps == [25.0, 20.0, 40.0, 60.0, 60.0, 5.0]


def test_connect_wait_retries_network_and_5xx_errors(monkeypatch):
    mod = _load_helper()
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")

    events = iter([
        mod.MyGlicoError("could not reach MyGlico: timed out", is_network_error=True),
        mod.MyGlicoError("MyGlico request failed with HTTP 503", status=503),
        {"active": True},
    ])

    def fake_check():
        item = next(events)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(client, "connect_check", fake_check)
    monkeypatch.setattr(
        client,
        "call_tool",
        lambda name, args: {
            "patient": {"name": "Carlos", "timezone": "America/Sao_Paulo"},
            "token": {},
            "scopes": ["glucose:read"],
        },
    )

    rc, result = client.connect_wait(sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)

    assert rc == 0
    assert result["connected"] is True
    assert clock.sleeps == [5.0, 5.0]


def test_connect_wait_aborts_on_definitive_403_error(monkeypatch, capsys):
    mod = _load_helper()
    clock = FakeClock()
    monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    monkeypatch.setattr(mod.time, "monotonic", clock.monotonic)

    def raise_403(self):
        raise mod.MyGlicoError(
            "MyGlico request failed with HTTP 403",
            status=403,
            detail="insufficient_scope",
        )

    monkeypatch.setattr(mod.Client, "connect_check", raise_403)

    rc = mod.main(["connect-wait"])
    captured = capsys.readouterr()

    assert rc == 1
    assert clock.sleeps == []
    err = json.loads(captured.err)
    assert err["status"] == 403
    assert err["detail"] == "insufficient_scope"


def test_connect_wait_validates_positive_options_and_short_window(monkeypatch, capsys):
    mod = _load_helper()
    for flag, val in [
        ("--fast-interval", "0"),
        ("--slow-interval", "-1"),
        ("--fast-window", "0"),
        ("--timeout", "-5"),
        ("--fast-interval", "nan"),
        ("--slow-interval", "inf"),
        ("--fast-window=-inf", None),
        ("--timeout", "nan"),
    ]:
        argv = ["connect-wait", flag] if val is None else ["connect-wait", flag, val]
        rc = mod.main(argv)
        captured = capsys.readouterr()
        assert rc == 1
        err = json.loads(captured.err)
        assert "positive" in err["error"]

    clock = FakeClock()
    monkeypatch.setattr(mod.time, "sleep", clock.sleep)
    monkeypatch.setattr(mod.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(
        mod.Client,
        "connect_check",
        lambda self: (_ for _ in ()).throw(mod.MyGlicoError("HTTP 401", status=401)),
    )

    rc = mod.main([
        "--base-url", "http://127.0.0.1:8001",
        "connect-wait",
        "--fast-interval", "0.5",
        "--slow-interval", "1.0",
        "--fast-window", "1.0",
        "--timeout", "2.5",
    ])
    captured = capsys.readouterr()
    assert rc == 2
    out = json.loads(captured.out)
    assert out["connected"] is False
    assert out["status"] == "timeout"
    # t=0 -> 0.5, t=0.5 -> 0.5, t=1.0 -> 1.0, t=2.0 -> 0.5 (clamped to remaining 0.5)
    assert clock.sleeps == [0.5, 0.5, 1.0, 0.5]


def test_connect_wait_performs_final_check_at_deadline(monkeypatch):
    mod = _load_helper()
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")

    calls = {"check": 0}

    def fake_check():
        calls["check"] += 1
        # t=0 -> 401, t=5 -> 401, t=7 (deadline) -> connected!
        if calls["check"] < 3:
            raise mod.MyGlicoError("HTTP 401", status=401)
        return {"active": True}

    monkeypatch.setattr(client, "connect_check", fake_check)
    monkeypatch.setattr(
        client,
        "call_tool",
        lambda name, args: {
            "patient": {"name": "Clara", "timezone": "UTC"},
            "token": {},
            "scopes": ["glucose:read"],
        },
    )

    rc, result = client.connect_wait(
        fast_interval=5.0,
        slow_interval=10.0,
        fast_window=120.0,
        timeout=7.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert rc == 0
    assert result["connected"] is True
    assert result["patient"]["name"] == "Clara"
    assert calls["check"] == 3
    assert clock.sleeps == [5.0, 2.0]


def test_connect_wait_429_retry_after_exceeding_remaining_breaks_without_sleep(monkeypatch):
    mod = _load_helper()
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")

    calls = {"check": 0}

    def fake_check():
        calls["check"] += 1
        if calls["check"] == 1:
            raise mod.MyGlicoError("HTTP 401", status=401)
        raise mod.MyGlicoError("HTTP 429", status=429, retry_after=30.0)

    monkeypatch.setattr(client, "connect_check", fake_check)

    rc, result = client.connect_wait(
        fast_interval=5.0,
        slow_interval=10.0,
        fast_window=120.0,
        timeout=12.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert rc == mod.EXIT_TIMEOUT
    assert result["connected"] is False
    # t=0 -> 401, sleeps 5.0 -> t=5.0 -> 429 with Retry-After=30 > remaining 7.0 -> breaks immediately
    assert clock.sleeps == [5.0]
    assert calls["check"] == 2


def test_connect_wait_rejects_timeout_above_max(capsys):
    mod = _load_helper()
    rc = mod.main(["connect-wait", "--timeout", "1800.1"])
    captured = capsys.readouterr()
    assert rc == 1
    err = json.loads(captured.err)
    assert "1800" in err["error"]


def test_connect_wait_interval_floor_for_non_local_host(monkeypatch, capsys):
    mod = _load_helper()

    for flag in ("--fast-interval", "--slow-interval"):
        rc = mod.main(["connect-wait", flag, "0.5"])
        captured = capsys.readouterr()
        assert rc == 1
        err = json.loads(captured.err)
        assert "1" in err["error"]

    # Sub-second is allowed when sleep_fn is injected in tests, even for non-local host.
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")
    monkeypatch.setattr(
        client,
        "connect_check",
        lambda: (_ for _ in ()).throw(mod.MyGlicoError("HTTP 401", status=401)),
    )
    rc, _ = client.connect_wait(
        fast_interval=0.25,
        slow_interval=0.5,
        fast_window=0.5,
        timeout=1.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )
    assert rc == mod.EXIT_TIMEOUT
    assert clock.sleeps == [0.25, 0.25, 0.5]


def test_connect_wait_caps_429_backoff_exponent(monkeypatch):
    mod = _load_helper()
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")

    monkeypatch.setattr(
        client,
        "connect_check",
        lambda: (_ for _ in ()).throw(mod.MyGlicoError("HTTP 429", status=429)),
    )

    rc, _ = client.connect_wait(
        fast_interval=1.0,
        slow_interval=1.0,
        fast_window=1800.0,
        timeout=1800.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert rc == mod.EXIT_TIMEOUT
    assert len(clock.sleeps) > 15
    assert max(clock.sleeps) == 60.0


def test_connect_wait_caps_http_timeout_to_remaining_budget(monkeypatch):
    mod = _load_helper()
    clock = FakeClock()
    client = mod.Client("https://myglico.vercel.app", auth="env")
    monkeypatch.setenv("MYGLICO_TOKEN", "myglico_pat_" + "A" * 43)

    observed_timeouts: list[float] = []

    class FakeOpener:
        def open(self, request, timeout=None):
            observed_timeouts.append(timeout)
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                hdrs={},
                fp=io.BytesIO(b'{"detail": "not_connected"}'),
            )

    client._opener = FakeOpener()

    rc, _ = client.connect_wait(
        fast_interval=10.0,
        slow_interval=10.0,
        fast_window=120.0,
        timeout=12.5,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert rc == mod.EXIT_TIMEOUT
    # t=0: remaining=12.5 -> min(45, max(1, 12.5)) = 12.5
    # t=10: remaining=2.5 -> min(45, max(1, 2.5)) = 2.5
    # t=12.5: remaining=0.0 -> min(45, max(1, 0.0)) = 1.0
    assert observed_timeouts == [12.5, 2.5, 1.0]


def test_parse_retry_after():
    mod = _load_helper()
    assert mod._parse_retry_after(None) is None
    assert mod._parse_retry_after("") is None
    assert mod._parse_retry_after("   ") is None
    assert mod._parse_retry_after("0") is None
    assert mod._parse_retry_after("-5") is None
    assert mod._parse_retry_after("nan") is None
    assert mod._parse_retry_after("inf") is None
    assert mod._parse_retry_after("not-a-date") is None
    assert mod._parse_retry_after(" 15 ") == 15.0

    future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)
    future_hdr = email.utils.format_datetime(future)
    parsed_future = mod._parse_retry_after(future_hdr)
    assert parsed_future is not None and 20.0 <= parsed_future <= 35.0

    past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=30)
    past_hdr = email.utils.format_datetime(past)
    assert mod._parse_retry_after(past_hdr) is None


def test_request_handles_429_retry_after_urlerror_and_http_exception(monkeypatch):
    mod = _load_helper()
    client = mod.Client("https://myglico.vercel.app", auth="env")
    monkeypatch.setenv("MYGLICO_TOKEN", "myglico_pat_" + "A" * 43)

    class Opener429:
        def open(self, request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                429,
                "Too Many Requests",
                hdrs={"Retry-After": "12"},
                fp=io.BytesIO(b'{"detail": "slow down"}'),
            )

    client._opener = Opener429()
    with pytest.raises(mod.MyGlicoError) as exc_429:
        client._request("GET", "/api/integration/connect/check")
    assert exc_429.value.status == 429
    assert exc_429.value.detail == "slow down"
    assert exc_429.value.retry_after == 12.0

    class OpenerURLError:
        def open(self, request, timeout=None):
            raise urllib.error.URLError("dns failure")

    client._opener = OpenerURLError()
    with pytest.raises(mod.MyGlicoError) as exc_url:
        client._request("GET", "/api/integration/connect/check")
    assert exc_url.value.is_network_error is True
    assert "dns failure" in str(exc_url.value)

    class OpenerHTTPException:
        def open(self, request, timeout=None):
            raise http.client.RemoteDisconnected("Remote end closed connection without response")

    client._opener = OpenerHTTPException()
    with pytest.raises(mod.MyGlicoError) as exc_http:
        client._request("GET", "/api/integration/connect/check")
    assert exc_http.value.is_network_error is True
    assert mod._is_transient_error(exc_http.value) is True
