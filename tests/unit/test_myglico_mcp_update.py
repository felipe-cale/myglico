from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import time
import urllib.error
from pathlib import Path


class FakeResponse:
    def __init__(self, body: bytes, *, status: int = 200):
        self._body = body
        self.status = status
        self.headers = {"Content-Type": "application/json"}

    def read(self) -> bytes:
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


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_local_skill(tmp_path: Path, files: dict[str, bytes]) -> Path:
    skill_dir = tmp_path / "skill"
    for rel, content in files.items():
        dst = skill_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(content)
    return skill_dir


def _make_manifest(files: dict[str, bytes], *, version: str = "abc123def456") -> bytes:
    return json.dumps(
        {
            "schema_version": 1,
            "skill": "myglico",
            "version": version,
            "files": {
                rel: {
                    "path": f"/skill/{rel}",
                    "sha256": _sha256(content),
                    "bytes": len(content),
                }
                for rel, content in files.items()
            },
        }
    ).encode("utf-8")


def test_check_update_up_to_date_and_writes_restricted_state(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    skill_dir = _make_local_skill(tmp_path, files)
    manifest_bytes = _make_manifest(files)
    token_file = tmp_path / "state" / "token"
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))

    seen_urls: list[str] = []

    class Opener:
        def open(self, request, timeout=None):
            seen_urls.append(request.full_url)
            if request.full_url.endswith("/skill/version.json"):
                return FakeResponse(manifest_bytes)
            raise AssertionError(f"Unexpected download: {request.full_url}")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["check-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert len(seen_urls) == 1
    payload = json.loads(captured.out)
    assert payload["status"] == "up_to_date"
    assert payload["update_available"] is False
    state_file = token_file.parent / "skill-check.json"
    assert state_file.is_file()
    assert (os.stat(state_file).st_mode & 0o777) == 0o600


def test_check_update_outdated_reports_without_downloading_files(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    remote_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v2\n",
        "scripts/myglico_mcp.py": b"print('v2')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    manifest_bytes = _make_manifest(remote_files, version="v2hash")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    class Opener:
        def open(self, request, timeout=None):
            assert request.full_url.endswith("/skill/version.json")
            return FakeResponse(manifest_bytes)

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["check-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["status"] == "update_available"
    assert payload["update_available"] is True
    assert set(payload["changed_files"]) == {"SKILL.md", "scripts/myglico_mcp.py"}
    assert (skill_dir / "SKILL.md").read_bytes() == b"# Skill v1\n"


def test_check_update_if_due_respects_7_day_cadence(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    files = {
        "INSTALL.md": b"# Install\n",
        "SKILL.md": b"# Skill\n",
        "scripts/myglico_mcp.py": b"print('ok')\n",
    }
    skill_dir = _make_local_skill(tmp_path, files)
    manifest_bytes = _make_manifest(files)
    token_file = tmp_path / "state" / "token"
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))

    now = time.time()
    token_file.parent.mkdir(parents=True, exist_ok=True)
    (token_file.parent / "skill-check.json").write_text(
        json.dumps({"last_checked_epoch": now - 3600, "last_checked_at": "2026-12-17T00:00:00Z"}),
        encoding="utf-8",
    )

    calls = {"count": 0}

    class Opener:
        def open(self, request, timeout=None):
            calls["count"] += 1
            return FakeResponse(manifest_bytes)

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["check-update", "--if-due", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert calls["count"] == 0
    assert json.loads(captured.out)["status"] == "skipped_not_due"

    (token_file.parent / "skill-check.json").write_text(
        json.dumps({"last_checked_epoch": now - (8 * 24 * 3600), "last_checked_at": "2026-12-09T00:00:00Z"}),
        encoding="utf-8",
    )
    exit_code = mod.main(["check-update", "--if-due", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert calls["count"] == 1
    assert json.loads(captured.out)["status"] == "up_to_date"


def test_check_update_offline_does_not_fail_or_overwrite_state(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    files = {
        "INSTALL.md": b"# Install\n",
        "SKILL.md": b"# Skill\n",
        "scripts/myglico_mcp.py": b"print('ok')\n",
    }
    skill_dir = _make_local_skill(tmp_path, files)
    token_file = tmp_path / "state" / "token"
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    class Opener:
        def open(self, request, timeout=None):
            raise urllib.error.URLError("offline")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["check-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["status"] == "offline"
    assert payload["kept_local"] is True
    assert not (token_file.parent / "skill-check.json").exists()


def test_self_update_replaces_files_and_preserves_local_token(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    remote_files = {
        "INSTALL.md": b"# Install v2\n",
        "SKILL.md": b"# Skill v2\n",
        "scripts/myglico_mcp.py": b"print('v2')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    manifest_bytes = _make_manifest(remote_files, version="v2release")
    token_file = tmp_path / "state" / "token"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    secret = "myglico_pat_" + "Z" * 43
    token_file.write_text(secret + "\n", encoding="utf-8")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))

    routes = {
        "/skill/version.json": manifest_bytes,
        "/skill/INSTALL.md": remote_files["INSTALL.md"],
        "/skill/SKILL.md": remote_files["SKILL.md"],
        "/skill/scripts/myglico_mcp.py": remote_files["scripts/myglico_mcp.py"],
    }

    class Opener:
        def open(self, request, timeout=None):
            for suffix, body in routes.items():
                if request.full_url.endswith(suffix):
                    return FakeResponse(body)
            raise AssertionError(f"Unexpected URL: {request.full_url}")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["updated"] is True
    assert payload["status"] == "updated"
    for rel, expected in remote_files.items():
        assert (skill_dir / rel).read_bytes() == expected
    assert token_file.read_text(encoding="utf-8").strip() == secret


def test_self_update_rejects_hash_mismatch_and_invalid_syntax(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    # Case 1: hash mismatch
    bad_manifest = _make_manifest(
        {
            "INSTALL.md": b"# Install v2\n",
            "SKILL.md": b"# Skill v2\n",
            "scripts/myglico_mcp.py": b"print('v2')\n",
        }
    )

    class OpenerHashMismatch:
        def open(self, request, timeout=None):
            if request.full_url.endswith("/skill/version.json"):
                return FakeResponse(bad_manifest)
            if request.full_url.endswith("/skill/SKILL.md"):
                return FakeResponse(b"# TAMPERED\n")
            return FakeResponse(b"# Install v2\n" if request.full_url.endswith("INSTALL.md") else b"print('v2')\n")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: OpenerHashMismatch())
    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "hash mismatch" in json.loads(captured.err)["error"]
    assert (skill_dir / "SKILL.md").read_bytes() == b"# Skill v1\n"

    # Case 2: invalid Python syntax even with matching hash
    bad_py = b"def broken(:\n"
    syntax_files = {
        "INSTALL.md": b"# Install v2\n",
        "SKILL.md": b"# Skill v2\n",
        "scripts/myglico_mcp.py": bad_py,
    }
    syntax_manifest = _make_manifest(syntax_files)

    class OpenerBadSyntax:
        def open(self, request, timeout=None):
            if request.full_url.endswith("/skill/version.json"):
                return FakeResponse(syntax_manifest)
            for rel, content in syntax_files.items():
                if request.full_url.endswith(f"/skill/{rel}"):
                    return FakeResponse(content)
            raise AssertionError(request.full_url)

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: OpenerBadSyntax())
    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "syntax validation" in json.loads(captured.err)["error"]
    assert (skill_dir / "scripts/myglico_mcp.py").read_bytes() == b"print('v1')\n"


def test_self_update_rejects_unsafe_manifest_path(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    evil_manifest = json.dumps(
        {
            "schema_version": 1,
            "skill": "myglico",
            "version": "evil",
            "files": {
                "INSTALL.md": {"path": "https://evil.example/INSTALL.md", "sha256": "a" * 64},
                "SKILL.md": {"path": "/skill/SKILL.md", "sha256": "b" * 64},
                "scripts/myglico_mcp.py": {"path": "/skill/scripts/myglico_mcp.py", "sha256": "c" * 64},
            },
        }
    ).encode("utf-8")

    class Opener:
        def open(self, request, timeout=None):
            return FakeResponse(evil_manifest)

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "unsafe path" in json.loads(captured.err)["error"]


def test_self_update_if_due_runs_when_check_update_marked_update_available(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    remote_files = {
        "INSTALL.md": b"# Install v2\n",
        "SKILL.md": b"# Skill v2\n",
        "scripts/myglico_mcp.py": b"print('v2')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    manifest_bytes = _make_manifest(remote_files, version="v2release")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    routes = {
        "/skill/version.json": manifest_bytes,
        "/skill/INSTALL.md": remote_files["INSTALL.md"],
        "/skill/SKILL.md": remote_files["SKILL.md"],
        "/skill/scripts/myglico_mcp.py": remote_files["scripts/myglico_mcp.py"],
    }

    class Opener:
        def open(self, request, timeout=None):
            for suffix, body in routes.items():
                if request.full_url.endswith(suffix):
                    return FakeResponse(body)
            raise AssertionError(f"Unexpected URL: {request.full_url}")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())

    assert mod.main(["check-update", "--skill-dir", str(skill_dir)]) == 0
    check_payload = json.loads(capsys.readouterr().out)
    assert check_payload["status"] == "update_available"
    assert check_payload["update_available"] is True

    # check-update --if-due skips network but reflects update_available=True
    assert mod.main(["check-update", "--if-due", "--skill-dir", str(skill_dir)]) == 0
    skipped_payload = json.loads(capsys.readouterr().out)
    assert skipped_payload["status"] == "skipped_not_due"
    assert skipped_payload["update_available"] is True

    # self-update --if-due MUST NOT skip when state status == update_available
    assert mod.main(["self-update", "--if-due", "--skill-dir", str(skill_dir)]) == 0
    update_payload = json.loads(capsys.readouterr().out)
    assert update_payload["status"] == "updated"
    assert update_payload["updated"] is True
    for rel, expected in remote_files.items():
        assert (skill_dir / rel).read_bytes() == expected


def test_state_write_oserror_degrades_with_warning(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    remote_files = {
        "INSTALL.md": b"# Install v2\n",
        "SKILL.md": b"# Skill v2\n",
        "scripts/myglico_mcp.py": b"print('v2')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    manifest_bytes = _make_manifest(remote_files, version="v2release")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    routes = {
        "/skill/version.json": manifest_bytes,
        "/skill/INSTALL.md": remote_files["INSTALL.md"],
        "/skill/SKILL.md": remote_files["SKILL.md"],
        "/skill/scripts/myglico_mcp.py": remote_files["scripts/myglico_mcp.py"],
    }

    class Opener:
        def open(self, request, timeout=None):
            for suffix, body in routes.items():
                if request.full_url.endswith(suffix):
                    return FakeResponse(body)
            raise AssertionError(request.full_url)

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    original_open = mod.os.open

    def fail_state_open(path, *args, **kwargs):
        if str(path).endswith("skill-check.json"):
            raise PermissionError("read-only state dir")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(mod.os, "open", fail_state_open)

    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["updated"] is True
    assert "warning" in payload
    assert "read-only state dir" in payload["warning"]


def test_self_update_strict_manifest_validation_and_size_limits(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    bad_manifests = [
        (
            {
                "schema_version": 2,
                "skill": "myglico",
                "files": {
                    rel: {"path": f"/skill/{rel}", "sha256": "a" * 64}
                    for rel in mod.SKILL_REQUIRED_FILES
                },
            },
            "unsupported schema_version",
        ),
        (
            {
                "schema_version": 1,
                "skill": "other-skill",
                "files": {
                    rel: {"path": f"/skill/{rel}", "sha256": "a" * 64}
                    for rel in mod.SKILL_REQUIRED_FILES
                },
            },
            "unsupported skill",
        ),
        (
            {
                "schema_version": 1,
                "skill": "myglico",
                "files": {
                    "INSTALL.md": {"path": "/skill/%2e%2e/secret", "sha256": "a" * 64},
                    "SKILL.md": {"path": "/skill/SKILL.md", "sha256": "b" * 64},
                    "scripts/myglico_mcp.py": {"path": "/skill/scripts/myglico_mcp.py", "sha256": "c" * 64},
                },
            },
            "unsafe path",
        ),
        (
            {
                "schema_version": 1,
                "skill": "myglico",
                "files": {
                    "INSTALL.md": {"path": "/skill/SKILL.md", "sha256": "a" * 64},
                    "SKILL.md": {"path": "/skill/INSTALL.md", "sha256": "b" * 64},
                    "scripts/myglico_mcp.py": {"path": "/skill/scripts/myglico_mcp.py", "sha256": "c" * 64},
                },
            },
            "unsafe path",
        ),
        (
            {
                "schema_version": 1,
                "skill": "myglico",
                "files": {
                    "INSTALL.md": {
                        "path": "/skill/INSTALL.md",
                        "sha256": "a" * 64,
                        "bytes": mod.MAX_SKILL_FILE_BYTES + 1,
                    },
                    "SKILL.md": {"path": "/skill/SKILL.md", "sha256": "b" * 64},
                    "scripts/myglico_mcp.py": {"path": "/skill/scripts/myglico_mcp.py", "sha256": "c" * 64},
                },
            },
            "exceeds max size",
        ),
    ]

    for manifest_obj, expected_msg in bad_manifests:
        raw_manifest = json.dumps(manifest_obj).encode("utf-8")

        class Opener:
            def open(self, request, timeout=None):
                return FakeResponse(raw_manifest)

        monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
        exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
        captured = capsys.readouterr()
        assert exit_code == 1
        assert expected_msg in json.loads(captured.err)["error"]

    # Oversized manifest payload itself
    class OversizedManifestOpener:
        def open(self, request, timeout=None):
            return FakeResponse(b"{" + b" " * mod.MAX_SKILL_MANIFEST_BYTES + b"}")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: OversizedManifestOpener())
    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "manifest exceeds max allowed size" in json.loads(captured.err)["error"]


def test_self_update_rollback_on_second_replace_preserves_mode_and_removes_new_file(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    # First file (INSTALL.md) does NOT exist locally; second file (SKILL.md) exists with 0640;
    # third file (scripts/myglico_mcp.py) exists and triggers os.replace failure.
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir(parents=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_bytes(b"# Skill v1\n")
    os.chmod(skill_md, 0o640)
    helper_py = skill_dir / "scripts" / "myglico_mcp.py"
    helper_py.parent.mkdir(parents=True, exist_ok=True)
    helper_py.write_bytes(b"print('v1')\n")

    remote_files = {
        "INSTALL.md": b"# Install v2\n",
        "SKILL.md": b"# Skill v2\n",
        "scripts/myglico_mcp.py": b"print('v2')\n",
    }
    manifest_bytes = _make_manifest(remote_files, version="v2")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    class Opener:
        def open(self, request, timeout=None):
            if request.full_url.endswith("/skill/version.json"):
                return FakeResponse(manifest_bytes)
            for rel, content in remote_files.items():
                if request.full_url.endswith(f"/skill/{rel}"):
                    return FakeResponse(content)
            raise AssertionError(request.full_url)

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())

    real_replace = mod.os.replace
    replace_calls = {"count": 0}

    def flaky_replace(src, dst):
        replace_calls["count"] += 1
        # Fail on the 2nd file (SKILL.md) after INSTALL.md (new file) was already replaced
        if replace_calls["count"] == 2 and str(dst).endswith("SKILL.md"):
            raise OSError("simulated disk error on 2nd file")
        return real_replace(src, dst)

    monkeypatch.setattr(mod.os, "replace", flaky_replace)

    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "failed to write updated skill files" in json.loads(captured.err)["error"]
    assert not (skill_dir / "INSTALL.md").exists()
    assert skill_md.read_bytes() == b"# Skill v1\n"
    assert (os.stat(skill_md).st_mode & 0o777) == 0o640
    assert helper_py.read_bytes() == b"print('v1')\n"


def test_self_update_refuses_redirects_and_untrusted_host(monkeypatch, tmp_path, capsys):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    # Untrusted host
    monkeypatch.setenv("MYGLICO_BASE_URL", "https://evil.example")
    monkeypatch.delenv("MYGLICO_ALLOW_CUSTOM_HOST", raising=False)
    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "non-public host" in json.loads(captured.err)["error"]

    # Redirect 301/302 via _NoRedirect handler
    monkeypatch.delenv("MYGLICO_BASE_URL", raising=False)
    handler = mod._NoRedirect()
    for code in (301, 302):
        try:
            handler.redirect_request(None, None, code, "Found", {}, "https://evil.example")
            raise AssertionError("expected redirect to be refused")
        except mod.MyGlicoError as exc:
            assert "redirect refused" in str(exc)


def test_self_update_download_failure_after_manifest_keeps_local_files(
    monkeypatch, tmp_path, capsys
):
    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    remote_files = {
        "INSTALL.md": b"# Install v2\n",
        "SKILL.md": b"# Skill v2\n",
        "scripts/myglico_mcp.py": b"print('v2')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    manifest_bytes = _make_manifest(remote_files, version="v2")
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    class Opener:
        def open(self, request, timeout=None):
            if request.full_url.endswith("/skill/version.json"):
                return FakeResponse(manifest_bytes)
            if request.full_url.endswith("/skill/SKILL.md"):
                raise urllib.error.URLError("connection reset")
            return FakeResponse(remote_files["INSTALL.md"])

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["self-update", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["status"] == "offline"
    assert payload["kept_local"] is True
    assert payload["update_available"] is True
    for rel, expected in local_files.items():
        assert (skill_dir / rel).read_bytes() == expected


def test_self_update_if_due_429_degrades_softly(monkeypatch, tmp_path, capsys):
    import io

    mod = _load_helper()
    local_files = {
        "INSTALL.md": b"# Install v1\n",
        "SKILL.md": b"# Skill v1\n",
        "scripts/myglico_mcp.py": b"print('v1')\n",
    }
    skill_dir = _make_local_skill(tmp_path, local_files)
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(tmp_path / "state" / "token"))

    class Opener:
        def open(self, request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                429,
                "Too Many Requests",
                hdrs={},
                fp=io.BytesIO(b'{"detail": "rate_limited"}'),
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())
    exit_code = mod.main(["self-update", "--if-due", "--skill-dir", str(skill_dir)])
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["status"] == "offline"
    assert payload["kept_local"] is True
    assert payload["updated"] is False
