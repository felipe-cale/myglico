from __future__ import annotations

import http.client
import importlib.util
import io
import json
import sys
import types
import urllib.error
from pathlib import Path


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


def test_disconnect_local_token_revokes_on_server_then_removes_file(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    token_file = tmp_path / "token"
    secret = "myglico_pat_" + "A" * 43
    token_file.write_text(secret + "\n", encoding="utf-8")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)

    seen_auth: list[str | None] = []

    class Opener:
        def open(self, request, timeout=None):
            assert request.get_method() == "POST"
            assert request.full_url.endswith("/api/integration/disconnect")
            seen_auth.append(request.get_header("Authorization"))
            return FakeResponse(
                json.dumps(
                    {
                        "disconnected": True,
                        "integration_token": {"id": "tok-1", "status": "revoked"},
                    }
                ).encode("utf-8")
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["--auth", "local", "disconnect"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert seen_auth == [f"Bearer {secret}"]
    assert not token_file.exists()
    assert secret not in captured.out
    assert secret not in captured.err
    payload = json.loads(captured.out)
    assert payload["disconnected"] is True
    assert payload["status"] == "revoked"
    assert payload["auth_source"] == "local"
    assert payload["local_token_removed"] is True


def test_disconnect_network_failure_keeps_local_token_and_fails(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    token_file = tmp_path / "token"
    secret = "myglico_pat_" + "B" * 43
    token_file.write_text(secret + "\n", encoding="utf-8")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            raise urllib.error.URLError("connection reset")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["--auth", "local", "disconnect"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert calls["count"] == mod.DEFAULT_RETRY_ATTEMPTS
    assert token_file.exists()
    assert token_file.read_text(encoding="utf-8").strip() == secret
    assert captured.out == ""
    err = json.loads(captured.err)
    assert "could not reach MyGlico" in err["error"]


def test_disconnect_retries_incomplete_read_and_handles_401_if_first_revoked(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    token_file = tmp_path / "token"
    secret = "myglico_pat_" + "C" * 43
    token_file.write_text(secret + "\n", encoding="utf-8")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    calls = {"count": 0}

    class OpenerWith401Body:
        def open(self, request, timeout=None):
            calls["count"] += 1
            if calls["count"] == 1:
                return FakeResponse(http.client.IncompleteRead(b"{", 64))
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                hdrs={},
                fp=io.BytesIO(b'{"detail": "invalid_token"}'),
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: OpenerWith401Body())
    exit_code = mod.main(["--auth", "local", "disconnect"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert calls["count"] == 2
    assert not token_file.exists()
    payload = json.loads(captured.out)
    assert payload["disconnected"] is True
    assert payload["status"] == "already_inactive"
    assert payload["local_token_removed"] is True


def test_disconnect_401_already_revoked_removes_local_token(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    token_file = tmp_path / "token"
    secret = "myglico_pat_" + "D" * 43
    token_file.write_text(secret + "\n", encoding="utf-8")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)

    class Opener:
        def open(self, request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                hdrs={},
                fp=io.BytesIO(b'{"detail": "invalid_token"}'),
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["--auth", "local", "disconnect"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert not token_file.exists()
    payload = json.loads(captured.out)
    assert payload["disconnected"] is True
    assert payload["status"] == "already_inactive"
    assert payload["local_token_removed"] is True


def test_disconnect_missing_local_token_does_not_crash(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    token_file = tmp_path / "missing-token"
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)

    exit_code = mod.main(["--auth", "local", "disconnect"])
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["disconnected"] is True
    assert payload["status"] == "not_connected"
    assert payload["local_token_removed"] is False


def test_disconnect_env_token_revokes_and_warns_without_deleting_local_file(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    token_file = tmp_path / "token"
    token_file.write_text("myglico_pat_" + "L" * 43 + "\n", encoding="utf-8")
    env_secret = "myglico_pat_" + "E" * 43
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("MYGLICO_TOKEN", env_secret)

    class Opener:
        def open(self, request, timeout=None):
            assert request.get_header("Authorization") == f"Bearer {env_secret}"
            return FakeResponse(
                json.dumps(
                    {
                        "disconnected": True,
                        "integration_token": {"id": "tok-env", "status": "revoked"},
                    }
                ).encode("utf-8")
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["--auth", "auto", "disconnect"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert token_file.exists()
    assert env_secret not in captured.out
    payload = json.loads(captured.out)
    assert payload["disconnected"] is True
    assert payload["status"] == "revoked"
    assert payload["auth_source"] == "env"
    assert payload["local_token_removed"] is False
    assert payload["external_credential_action_required"] is True
    assert "MYGLICO_TOKEN" in payload["message"]


def test_disconnect_muse_token_revokes_and_warns_external_credential(
    monkeypatch, capsys
):
    mod = _load_helper()
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)

    fake_dyn = types.ModuleType("dynamic_credentials")

    class DynamicCredentialError(Exception):
        pass

    def add_surrogate_to_request(request, cred_name, allowed_hosts=None):
        assert cred_name == "custom.myglico"
        request.add_header("Authorization", "Bearer surrogate_token")

    fake_dyn.DynamicCredentialError = DynamicCredentialError
    fake_dyn.add_surrogate_to_request = add_surrogate_to_request
    monkeypatch.setitem(sys.modules, "dynamic_credentials", fake_dyn)

    class Opener:
        def open(self, request, timeout=None):
            assert request.get_header("Authorization") == "Bearer surrogate_token"
            return FakeResponse(
                json.dumps(
                    {
                        "disconnected": True,
                        "integration_token": {"id": "tok-muse", "status": "revoked"},
                    }
                ).encode("utf-8")
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["--auth", "muse", "disconnect"])
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["disconnected"] is True
    assert payload["status"] == "revoked"
    assert payload["auth_source"] == "muse"
    assert payload["local_token_removed"] is False
    assert payload["external_credential_action_required"] is True
    assert "custom.myglico" in payload["message"]


def test_disconnect_200_without_disconnected_true_keeps_local_token(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    token_file = tmp_path / "token"
    secret = "myglico_pat_" + "F" * 43
    token_file.write_text(secret + "\n", encoding="utf-8")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)

    class Opener:
        def open(self, request, timeout=None):
            return FakeResponse(json.dumps({"disconnected": False}).encode("utf-8"))

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["--auth", "local", "disconnect"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert token_file.exists()
    assert token_file.read_text(encoding="utf-8").strip() == secret
    assert "did not confirm token revocation" in json.loads(captured.err)["error"]


def test_disconnect_http_500_and_429_preserve_local_token(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    token_file = tmp_path / "token"
    secret = "myglico_pat_" + "G" * 43
    token_file.write_text(secret + "\n", encoding="utf-8")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)

    for status, reason in ((500, "Internal Server Error"), (429, "Too Many Requests")):
        class Opener:
            def open(self, request, timeout=None):
                raise urllib.error.HTTPError(
                    request.full_url,
                    status,
                    reason,
                    hdrs={},
                    fp=io.BytesIO(b'{"detail": "server_error"}'),
                )

        monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
        exit_code = mod.main(["--auth", "local", "disconnect"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert token_file.exists()
        assert token_file.read_text(encoding="utf-8").strip() == secret
        assert f"HTTP {status}" in json.loads(captured.err)["error"]
