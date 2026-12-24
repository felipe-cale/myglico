from __future__ import annotations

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


class FakeResponse:
    def __init__(
        self,
        body: bytes | Exception,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ):
        self._body = body
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self) -> bytes:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class BrokenErrorStream:
    def __init__(self, exc: Exception):
        self._exc = exc

    def read(self) -> bytes:
        raise self._exc

    def close(self) -> None:
        pass


def _make_client(mod, monkeypatch, opener):
    sleeps: list[float] = []
    monkeypatch.setenv("MYGLICO_TOKEN", "myglico_pat_" + "T" * 43)
    client = mod.Client("https://myglico.vercel.app", auth="env", sleep_fn=sleeps.append)
    client._opener = opener
    return client, sleeps


@pytest.mark.parametrize(
    "incomplete_exc",
    [
        http.client.IncompleteRead(b"", 774),
        http.client.IncompleteRead(b'{"jsonrpc":"2.0",', 120),
    ],
)
def test_incomplete_read_0_bytes_and_partial_retries_and_succeeds(
    monkeypatch, incomplete_exc
):
    mod = _load_helper()
    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            if calls["count"] == 1:
                return FakeResponse(incomplete_exc)
            return FakeResponse(b'{"active": true}')

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    result = client.connect_check()

    assert result == {"active": True}
    assert calls["count"] == 2
    assert sleeps == [0.5]


def test_http_error_incomplete_read_body_preserves_status_without_retry_on_422(monkeypatch):
    mod = _load_helper()
    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            raise urllib.error.HTTPError(
                request.full_url,
                422,
                "Unprocessable Entity",
                hdrs={},
                fp=BrokenErrorStream(http.client.IncompleteRead(b"{", 50)),
            )

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client._request("GET", "/api/integration/connect/check")

    assert exc_info.value.status == 422
    assert exc_info.value.is_network_error is False
    assert calls["count"] == 1
    assert sleeps == []


def test_http_error_incomplete_read_body_preserves_503_and_retries(monkeypatch):
    mod = _load_helper()
    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            if calls["count"] == 1:
                raise urllib.error.HTTPError(
                    request.full_url,
                    503,
                    "Service Unavailable",
                    hdrs={},
                    fp=BrokenErrorStream(http.client.IncompleteRead(b"", 128)),
                )
            return FakeResponse(b'{"active": true}')

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    result = client.connect_check()

    assert result == {"active": True}
    assert calls["count"] == 2
    assert sleeps == [0.5]


def test_register_retries_incomplete_read_with_identical_bytes_and_returns_duplicate(
    monkeypatch, capsys
):
    mod = _load_helper()
    secret_token = "myglico_pat_" + "R" * 43
    monkeypatch.setenv("MYGLICO_TOKEN", secret_token)
    sleeps: list[float] = []
    monkeypatch.setattr(mod.time, "sleep", sleeps.append)

    recorded_bodies: list[bytes] = []
    tool_call_attempts = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            payload = json.loads(request.data.decode("utf-8"))
            method = payload["method"]
            if method == "initialize":
                return FakeResponse(
                    json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": {}}).encode("utf-8")
                )
            if method == "notifications/initialized":
                return FakeResponse(b"", status=204)
            assert method == "tools/call"
            recorded_bodies.append(request.data)
            tool_call_attempts["count"] += 1
            if tool_call_attempts["count"] == 1:
                # Simulate server saved the reading, then connection broke on response read.
                return FakeResponse(http.client.IncompleteRead(b"", 774))
            return FakeResponse(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {
                            "structuredContent": {
                                "id": "rec_123",
                                "glucose_mg_dl": 124,
                                "duplicate": True,
                            }
                        },
                    }
                ).encode("utf-8")
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())

    rc = mod.main(
        [
            "--auth",
            "env",
            "register",
            "--glucose",
            "124",
            "--measured-at",
            "2026-12-17T12:00:00-03:00",
            "--user-confirmed",
            "--idempotency-key",
            "idem-key-001",
            "--context",
            "pre_lunch",
            "--source",
            "photo",
        ]
    )
    captured = capsys.readouterr()

    assert rc == 0
    assert secret_token not in captured.out
    assert secret_token not in captured.err
    assert len(recorded_bodies) == 2
    assert recorded_bodies[0] == recorded_bodies[1]
    assert sleeps == [0.5]
    out = json.loads(captured.out)
    assert out["duplicate"] is True
    assert out["id"] == "rec_123"


def test_mcp_handshake_and_reads_retry_on_transient_errors(monkeypatch):
    mod = _load_helper()
    init_calls = {"count": 0}
    list_calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            if request.full_url.endswith("/api/integration/report.pdf?id=1"):
                return FakeResponse(b"%PDF-1.4\n%ok\n%%EOF\n")
            payload = json.loads(request.data.decode("utf-8"))
            method = payload["method"]
            if method == "initialize":
                init_calls["count"] += 1
                if init_calls["count"] == 1:
                    raise http.client.RemoteDisconnected("closed")
                return FakeResponse(
                    json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": {}}).encode("utf-8")
                )
            if method == "notifications/initialized":
                return FakeResponse(b"", status=204)
            list_calls["count"] += 1
            if list_calls["count"] == 1:
                raise urllib.error.HTTPError(
                    request.full_url,
                    502,
                    "Bad Gateway",
                    hdrs={},
                    fp=io.BytesIO(b"bad gateway"),
                )
            return FakeResponse(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {"structuredContent": {"items": []}},
                    }
                ).encode("utf-8")
            )

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    result = client.call_tool("myglico_list_glucose_readings", {"limit": 10})

    assert result == {"items": []}
    assert init_calls["count"] == 2
    assert list_calls["count"] == 2
    assert sleeps == [0.5, 0.5]


@pytest.mark.parametrize("status", [502, 503, 504])
def test_retries_on_502_503_504_and_succeeds(monkeypatch, status):
    mod = _load_helper()
    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            if calls["count"] < 3:
                raise urllib.error.HTTPError(
                    request.full_url,
                    status,
                    "Transient",
                    hdrs={},
                    fp=io.BytesIO(b'{"detail": "temporary"}'),
                )
            return FakeResponse(b'{"active": true}')

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    assert client.connect_check() == {"active": True}
    assert calls["count"] == 3
    assert sleeps == [0.5, 1.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422, 429])
def test_no_retry_on_4xx_and_429_outside_connect_wait(monkeypatch, status):
    mod = _load_helper()
    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            raise urllib.error.HTTPError(
                request.full_url,
                status,
                "Client Error",
                hdrs={},
                fp=io.BytesIO(b'{"detail": "nope"}'),
            )

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client.connect_check()

    assert exc_info.value.status == status
    assert calls["count"] == 1
    assert sleeps == []


def test_no_retry_on_json_rpc_error_even_with_http_200(monkeypatch):
    mod = _load_helper()
    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            payload = json.loads(request.data.decode("utf-8"))
            method = payload["method"]
            if method == "initialize":
                return FakeResponse(
                    json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": {}}).encode("utf-8")
                )
            if method == "notifications/initialized":
                return FakeResponse(b"", status=204)
            calls["count"] += 1
            return FakeResponse(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "error": {"code": -32602, "message": "invalid glucose"},
                    }
                ).encode("utf-8"),
                status=200,
            )

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client.call_tool("myglico_register_glucose", {"glucose_mg_dl": 9999})

    assert exc_info.value.status == 200
    assert "invalid glucose" in str(exc_info.value)
    assert calls["count"] == 1
    assert sleeps == []


def test_no_retry_on_connect_start(monkeypatch):
    mod = _load_helper()
    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            return FakeResponse(http.client.IncompleteRead(b"", 100))

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client.connect_start()

    assert exc_info.value.is_network_error is True
    assert calls["count"] == 1
    assert sleeps == []


def test_retry_exhaustion_fails_explicitly_and_exits_1(monkeypatch, capsys):
    mod = _load_helper()
    secret_token = "myglico_pat_" + "E" * 43
    monkeypatch.setenv("MYGLICO_TOKEN", secret_token)
    sleeps: list[float] = []
    monkeypatch.setattr(mod.time, "sleep", sleeps.append)

    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            return FakeResponse(http.client.IncompleteRead(b"", 774))

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())

    rc = mod.main(["--auth", "env", "me"])
    captured = capsys.readouterr()

    assert rc == 1
    assert calls["count"] == 3
    assert sleeps == [0.5, 1.0]
    assert secret_token not in captured.out
    assert secret_token not in captured.err
    err = json.loads(captured.err)
    assert "after 3 attempts" in err["error"]
    assert "IncompleteRead" in err["error"]


def test_download_report_retries_incomplete_read_on_pdf_fetch(monkeypatch, tmp_path):
    mod = _load_helper()
    pdf_calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            if request.full_url.endswith("/api/integration/report.pdf?id=r1"):
                pdf_calls["count"] += 1
                if pdf_calls["count"] == 1:
                    return FakeResponse(http.client.IncompleteRead(b"%PDF-", 4096))
                return FakeResponse(b"%PDF-1.4\n%report\n%%EOF\n", headers={"Content-Type": "application/pdf"})
            payload = json.loads(request.data.decode("utf-8"))
            method = payload["method"]
            if method == "initialize":
                return FakeResponse(
                    json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": {}}).encode("utf-8")
                )
            if method == "notifications/initialized":
                return FakeResponse(b"", status=204)
            return FakeResponse(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {
                            "structuredContent": {
                                "download_path": "/api/integration/report.pdf?id=r1",
                                "filename": "relatorio.pdf",
                                "lang": "pt-BR",
                            }
                        },
                    }
                ).encode("utf-8")
            )

    client, sleeps = _make_client(mod, monkeypatch, Opener())
    out_file = tmp_path / "report.pdf"
    result = client.download_report({"lang": "pt-BR"}, str(out_file), force=True)

    assert pdf_calls["count"] == 2
    assert sleeps == [0.5]
    assert result["bytes"] == len(b"%PDF-1.4\n%report\n%%EOF\n")
    assert out_file.read_bytes() == b"%PDF-1.4\n%report\n%%EOF\n"


def _report_prepare_opener(pdf_handler):
    class Opener:
        def open(self, request, timeout=None):
            if request.full_url.endswith("/api/integration/report.pdf?id=r1"):
                return pdf_handler(request)
            payload = json.loads(request.data.decode("utf-8"))
            method = payload["method"]
            if method == "initialize":
                return FakeResponse(
                    json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": {}}).encode("utf-8")
                )
            if method == "notifications/initialized":
                return FakeResponse(b"", status=204)
            return FakeResponse(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {
                            "structuredContent": {
                                "download_path": "/api/integration/report.pdf?id=r1",
                                "filename": "relatorio.pdf",
                                "lang": "pt-BR",
                            }
                        },
                    }
                ).encode("utf-8")
            )

    return Opener()


def test_download_report_respects_retry_after_with_positive_slop(monkeypatch, tmp_path):
    mod = _load_helper()
    pdf_calls = {"count": 0}

    def pdf_handler(request):
        pdf_calls["count"] += 1
        if pdf_calls["count"] == 1:
            raise urllib.error.HTTPError(
                request.full_url,
                429,
                "Too Many Requests",
                hdrs={"Retry-After": "12"},
                fp=io.BytesIO(b'{"detail": "rate_limited"}'),
            )
        return FakeResponse(b"%PDF-1.4\n%ok\n%%EOF\n", headers={"Content-Type": "application/pdf"})

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    out_file = tmp_path / "report.pdf"
    result = client.download_report({"lang": "pt-BR"}, str(out_file), force=True)

    assert pdf_calls["count"] == 2
    assert len(sleeps) == 1
    assert sleeps[0] >= 12.0
    assert sleeps[0] == pytest.approx(12.0 + mod.DEFAULT_RETRY_AFTER_SLOP)
    assert result["bytes"] == len(b"%PDF-1.4\n%ok\n%%EOF\n")
    assert out_file.read_bytes() == b"%PDF-1.4\n%ok\n%%EOF\n"


def test_download_report_fails_immediately_when_retry_after_exceeds_cap(monkeypatch, tmp_path):
    mod = _load_helper()
    pdf_calls = {"count": 0}

    def pdf_handler(request):
        pdf_calls["count"] += 1
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            hdrs={"Retry-After": "300"},
            fp=io.BytesIO(b'{"detail": "rate_limited"}'),
        )

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    out_file = tmp_path / "report.pdf"
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client.download_report({"lang": "pt-BR"}, str(out_file), force=True)

    assert exc_info.value.status == 429
    assert exc_info.value.retry_after == 300.0
    assert pdf_calls["count"] == 1
    assert sleeps == []
    assert not out_file.exists()


def test_download_report_429_without_retry_after_uses_increasing_backoff_and_gives_up(
    monkeypatch, tmp_path
):
    mod = _load_helper()
    pdf_calls = {"count": 0}

    def pdf_handler(request):
        pdf_calls["count"] += 1
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            hdrs={},
            fp=io.BytesIO(b'{"detail": "rate_limited"}'),
        )

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client.download_report({"lang": "pt-BR"}, str(tmp_path / "report.pdf"), force=True)

    assert exc_info.value.status == 429
    assert pdf_calls["count"] == 4
    assert sleeps == [2.0, 4.0, 8.0]


def test_download_report_incomplete_read_backoff_and_exhaustion(monkeypatch, tmp_path):
    mod = _load_helper()
    pdf_calls = {"count": 0}

    def pdf_handler(request):
        pdf_calls["count"] += 1
        return FakeResponse(http.client.IncompleteRead(b"%PDF-", 14533))

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client.download_report({"lang": "pt-BR"}, str(tmp_path / "report.pdf"), force=True)

    assert exc_info.value.is_network_error is True
    assert "after 4 attempts" in str(exc_info.value)
    assert pdf_calls["count"] == 4
    assert sleeps == [0.5, 1.0, 2.0]


@pytest.mark.parametrize("status", [400, 403, 404, 422])
def test_download_report_no_retry_on_definitive_4xx(monkeypatch, tmp_path, status):
    mod = _load_helper()
    pdf_calls = {"count": 0}

    def pdf_handler(request):
        pdf_calls["count"] += 1
        raise urllib.error.HTTPError(
            request.full_url,
            status,
            "Client Error",
            hdrs={},
            fp=io.BytesIO(b'{"detail": "nope"}'),
        )

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client.download_report({"lang": "pt-BR"}, str(tmp_path / "report.pdf"), force=True)

    assert exc_info.value.status == status
    assert pdf_calls["count"] == 1
    assert sleeps == []


@pytest.mark.parametrize("bad_header", ["not-a-number", "-5", "0"])
def test_download_report_malformed_retry_after_falls_back_to_backoff(
    monkeypatch, tmp_path, bad_header
):
    mod = _load_helper()
    pdf_calls = {"count": 0}

    def pdf_handler(request):
        pdf_calls["count"] += 1
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            hdrs={"Retry-After": bad_header},
            fp=io.BytesIO(b'{"detail": "rate_limited"}'),
        )

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    with pytest.raises(mod.MyGlicoError) as exc_info:
        client.download_report({"lang": "pt-BR"}, str(tmp_path / "report.pdf"), force=True)

    assert exc_info.value.status == 429
    assert exc_info.value.retry_after is None
    assert pdf_calls["count"] == 4
    assert sleeps == [2.0, 4.0, 8.0]


def test_download_report_uses_json_retry_after_fallback(monkeypatch, tmp_path):
    mod = _load_helper()
    pdf_calls = {"count": 0}

    def pdf_handler(request):
        pdf_calls["count"] += 1
        if pdf_calls["count"] == 1:
            raise urllib.error.HTTPError(
                request.full_url,
                429,
                "Too Many Requests",
                hdrs={},
                fp=io.BytesIO(b'{"detail": "rate_limited", "retry_after": 7}'),
            )
        return FakeResponse(b"%PDF-1.4\n%ok\n%%EOF\n", headers={"Content-Type": "application/pdf"})

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    out_file = tmp_path / "report.pdf"
    result = client.download_report({"lang": "pt-BR"}, str(out_file), force=True)

    assert pdf_calls["count"] == 2
    assert sleeps == [pytest.approx(7.0 + mod.DEFAULT_RETRY_AFTER_SLOP)]
    assert out_file.read_bytes() == b"%PDF-1.4\n%ok\n%%EOF\n"
    assert result["bytes"] == len(b"%PDF-1.4\n%ok\n%%EOF\n")


def test_download_report_retries_truncated_pdf_without_eof(monkeypatch, tmp_path):
    mod = _load_helper()
    pdf_calls = {"count": 0}
    valid_pdf = b"%PDF-1.4\n%complete\n%%EOF\n"

    def pdf_handler(request):
        pdf_calls["count"] += 1
        if pdf_calls["count"] == 1:
            return FakeResponse(b"%PDF-1.4\n%truncated-no-eof", headers={"Content-Type": "application/pdf"})
        return FakeResponse(valid_pdf, headers={"Content-Type": "application/pdf"})

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    out_file = tmp_path / "report.pdf"
    result = client.download_report({"lang": "pt-BR"}, str(out_file), force=True)

    assert pdf_calls["count"] == 2
    assert sleeps == [0.5]
    assert out_file.read_bytes() == valid_pdf
    assert result["bytes"] == len(valid_pdf)
    assert [p.name for p in tmp_path.iterdir()] == ["report.pdf"]


def test_download_report_retries_content_length_mismatch(monkeypatch, tmp_path):
    mod = _load_helper()
    pdf_calls = {"count": 0}
    valid_pdf = b"%PDF-1.4\n%complete\n%%EOF\n"

    def pdf_handler(request):
        pdf_calls["count"] += 1
        if pdf_calls["count"] == 1:
            return FakeResponse(
                valid_pdf,
                headers={"Content-Type": "application/pdf", "Content-Length": str(len(valid_pdf) + 50)},
            )
        return FakeResponse(
            valid_pdf,
            headers={"Content-Type": "application/pdf", "Content-Length": str(len(valid_pdf))},
        )

    client, sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    out_file = tmp_path / "report.pdf"
    result = client.download_report({"lang": "pt-BR"}, str(out_file), force=True)

    assert pdf_calls["count"] == 2
    assert sleeps == [0.5]
    assert out_file.read_bytes() == valid_pdf
    assert result["bytes"] == len(valid_pdf)


def test_download_report_atomic_write_preserves_target_on_replace_error(monkeypatch, tmp_path):
    mod = _load_helper()
    valid_pdf = b"%PDF-1.4\n%new\n%%EOF\n"

    def pdf_handler(request):
        return FakeResponse(valid_pdf, headers={"Content-Type": "application/pdf"})

    out_file = tmp_path / "report.pdf"
    out_file.write_bytes(b"%PDF-1.4\n%existing\n%%EOF\n")

    def failing_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(mod.os, "replace", failing_replace)
    client, _sleeps = _make_client(mod, monkeypatch, _report_prepare_opener(pdf_handler))
    with pytest.raises(OSError, match="disk full"):
        client.download_report({"lang": "pt-BR"}, str(out_file), force=True)

    assert out_file.read_bytes() == b"%PDF-1.4\n%existing\n%%EOF\n"
    assert [p.name for p in tmp_path.iterdir()] == ["report.pdf"]


def test_rate_limit_server_rounds_retry_after_up_with_ceil(monkeypatch):
    from app.core import rate_limit

    rate_limit.reset_for_tests()
    times = iter([100.0] * 10 + [100.2])
    monkeypatch.setattr(rate_limit, "monotonic", lambda: next(times))

    for _ in range(10):
        allowed, retry_after = rate_limit.consume("integration_report", "127.0.0.1", "acct-1")
        assert allowed is True
        assert retry_after == 0

    allowed, retry_after = rate_limit.consume("integration_report", "127.0.0.1", "acct-1")
    assert allowed is False
    assert retry_after == 60
    rate_limit.reset_for_tests()

