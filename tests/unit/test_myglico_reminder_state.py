from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path


def _load_helper():
    script_path = (
        Path(__file__).resolve().parents[2]
        / "skills"
        / "myglico"
        / "scripts"
        / "myglico_mcp.py"
    )
    spec = importlib.util.spec_from_file_location("myglico_mcp_reminder", script_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["myglico_mcp_reminder"] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_reminder_state_is_local_only(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_dir = tmp_path / "state-dir"
    state_file = state_dir / "reminder.json"
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    assert mod.main(["reminder-state"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state == {
        "preference": "unset",
        "snoozed_until": None,
        "last_notified_at": None,
        "last_reading_seen_at": None,
        "last_checked_at": None,
    }
    assert not state_file.exists()

    assert mod.main(["reminder-state", "--snooze-days", "3", "--notified-now", "--checked-now"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["snoozed_until"] is not None
    assert state["last_notified_at"] is not None
    assert state["last_checked_at"] is not None
    assert state["last_checked_at"].endswith("Z")
    assert stat.S_IMODE(os.stat(state_dir).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(state_file).st_mode) == 0o600

    assert mod.main(["reminder-state", "--clear-snooze"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["snoozed_until"] is None

    assert mod.main(["reminder-state", "--preference", "off"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "off"
    assert state["snoozed_until"] is None

    assert mod.main(
        ["reminder-state", "--preference", "on", "--last-reading-seen-at",
         "2026-12-17T10:00:00-03:00"]
    ) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "on"
    assert state["last_reading_seen_at"] == "2026-12-17T10:00:00-03:00"

    assert mod.main(
        ["reminder-state", "--last-reading-seen-at", "2026-12-17T13:00:00Z"]
    ) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["last_reading_seen_at"] == "2026-12-17T13:00:00Z"


def test_reminder_state_rejects_bad_snooze(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(tmp_path / "reminder.json"))
    for bad in ("0", "91", "-1"):
        assert mod.main(["reminder-state", "--snooze-days", bad]) == 1
        err = capsys.readouterr().err
        assert "Traceback" not in err
        payload = json.loads(err)
        assert "between 1 and 90" in payload["error"]


def test_reminder_state_rejects_invalid_last_reading_seen_at(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(tmp_path / "reminder.json"))
    for bad in ("not-a-date", "", "2026-12-17"):
        assert mod.main(["reminder-state", "--last-reading-seen-at", bad]) == 1
        err = capsys.readouterr().err
        assert "Traceback" not in err
        payload = json.loads(err)
        assert "ISO 8601" in payload["error"]


def test_reminder_state_off_never_keeps_snoozed_until(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    assert mod.main(["reminder-state", "--preference", "off", "--snooze-days", "3"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "off"
    assert state["snoozed_until"] is None

    assert mod.main(["reminder-state", "--snooze-days", "5"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "off"
    assert state["snoozed_until"] is None


def test_reminder_state_corrupt_non_object_and_invalid_preference(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    state_file.write_text("{corrupt json", encoding="utf-8")
    assert mod.main(["reminder-state"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "preference": "unset",
        "snoozed_until": None,
        "last_notified_at": None,
        "last_reading_seen_at": None,
        "last_checked_at": None,
    }

    state_file.write_text('["not", "an", "object"]', encoding="utf-8")
    assert mod.main(["reminder-state"]) == 0
    assert json.loads(capsys.readouterr().out)["preference"] == "unset"

    state_file.write_text(json.dumps({"preference": "maybe", "snoozed_until": 123}), encoding="utf-8")
    assert mod.main(["reminder-state"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "unset"
    assert state["snoozed_until"] is None


def test_reminder_state_fixes_0644_permissions_on_write(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    state_file.write_text(json.dumps({"preference": "unset"}), encoding="utf-8")
    os.chmod(state_file, 0o644)
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    assert mod.main(["reminder-state", "--preference", "on"]) == 0
    capsys.readouterr()
    assert stat.S_IMODE(os.stat(state_file).st_mode) == 0o600


def test_reminder_state_rejects_symlink_with_clean_json_error(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    target = tmp_path / "target.json"
    target.write_text(json.dumps({"preference": "off"}), encoding="utf-8")
    link = tmp_path / "reminder.json"
    link.symlink_to(target)
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(link))

    assert mod.main(["reminder-state"]) == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "symlink" in json.loads(err)["error"]

    assert mod.main(["reminder-state", "--preference", "on"]) == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "symlink" in json.loads(err)["error"]
    assert json.loads(target.read_text(encoding="utf-8"))["preference"] == "off"


def test_reminder_state_read_permission_error_raises_myglico_error(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    state_file.write_text(json.dumps({"preference": "off"}), encoding="utf-8")
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    real_open = os.open

    def deny_open(path, *args, **kwargs):
        if Path(path) == state_file:
            raise PermissionError("permission denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_open)
    assert mod.main(["reminder-state"]) == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "failed to read reminder state" in json.loads(err)["error"]


def test_reminder_state_write_error_cleans_temp_file(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    def fail_replace(src, dst):
        raise PermissionError("read-only directory")

    monkeypatch.setattr(os, "replace", fail_replace)
    assert mod.main(["reminder-state", "--preference", "on"]) == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "failed to write reminder state" in json.loads(err)["error"]
    leftover = [p for p in tmp_path.iterdir() if p.name.startswith(".reminder.json.tmp.")]
    assert leftover == []


def test_disconnect_removes_local_reminder_state_without_failing_if_absent(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    token_file = tmp_path / "token"
    reminder_file = tmp_path / "reminder.json"
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_REMINDER_STATE_FILE", raising=False)
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)

    class FakeResponse:
        status = 200
        headers = {"Content-Type": "application/json"}

        def read(self):
            return json.dumps({"disconnected": True}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class Opener:
        def open(self, request, timeout=None):
            return FakeResponse()

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a, **kw: Opener())

    token_file.write_text("myglico_pat_" + "A" * 43 + "\n", encoding="utf-8")
    reminder_file.write_text(json.dumps({"preference": "on"}), encoding="utf-8")
    assert mod.main(["--auth", "local", "disconnect"]) == 0
    capsys.readouterr()
    assert not token_file.exists()
    assert not reminder_file.exists()

    token_file.write_text("myglico_pat_" + "B" * 43 + "\n", encoding="utf-8")
    assert mod.main(["--auth", "local", "disconnect"]) == 0
    capsys.readouterr()
    assert not token_file.exists()


def test_reminder_state_legacy_file_without_last_checked_at_and_checked_now(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    state_file.write_text(
        json.dumps(
            {
                "preference": "on",
                "snoozed_until": None,
                "last_notified_at": None,
                "last_reading_seen_at": "2026-12-17T19:37:00-03:00",
            }
        ),
        encoding="utf-8",
    )
    assert mod.main(["reminder-state"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "on"
    assert state["last_reading_seen_at"] == "2026-12-17T19:37:00-03:00"
    assert state["last_checked_at"] is None

    assert mod.main(["reminder-state", "--checked-now"]) == 0
    updated = json.loads(capsys.readouterr().out)
    assert isinstance(updated["last_checked_at"], str)
    assert updated["last_checked_at"].endswith("Z")
    assert stat.S_IMODE(os.stat(state_file).st_mode) == 0o600

    state_file.write_text(json.dumps({"preference": "on", "last_checked_at": 12345}), encoding="utf-8")
    assert mod.main(["reminder-state"]) == 0
    normalized = json.loads(capsys.readouterr().out)
    assert normalized["last_checked_at"] is None


def test_snooze_clears_last_notified_at_and_promotes_unset_to_on(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    assert mod.main(["reminder-state", "--notified-now"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "unset"
    assert state["last_notified_at"] is not None

    assert mod.main(["reminder-state", "--snooze-days", "1"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "on"
    assert state["snoozed_until"] is not None
    assert state["last_notified_at"] is None


def test_clear_notified_flag_and_legacy_state_compatibility(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    # Legacy state file without last_checked_at and with last_notified_at set
    state_file.write_text(
        json.dumps(
            {
                "preference": "off",
                "snoozed_until": None,
                "last_notified_at": "2026-12-10T10:00:00Z",
                "last_reading_seen_at": "2026-12-01T10:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    assert mod.main(["reminder-state", "--preference", "on", "--clear-snooze", "--clear-notified"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["preference"] == "on"
    assert state["snoozed_until"] is None
    assert state["last_notified_at"] is None
    assert state["last_reading_seen_at"] == "2026-12-01T10:00:00Z"
    assert state["last_checked_at"] is None


def test_last_reading_seen_at_never_regresses_on_retroactive_reading(tmp_path, monkeypatch, capsys):
    mod = _load_helper()
    state_file = tmp_path / "reminder.json"
    monkeypatch.setenv("MYGLICO_REMINDER_STATE_FILE", str(state_file))

    assert mod.main(
        ["reminder-state", "--last-reading-seen-at", "2026-12-17T10:00:00-03:00"]
    ) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["last_reading_seen_at"] == "2026-12-17T10:00:00-03:00"

    # Older/retroactive reading (same day, earlier hour; or days earlier) must not regress
    assert mod.main(
        ["reminder-state", "--last-reading-seen-at", "2026-12-10T08:00:00-03:00"]
    ) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["last_reading_seen_at"] == "2026-12-17T10:00:00-03:00"

    # Newer reading updates
    assert mod.main(
        ["reminder-state", "--last-reading-seen-at", "2026-12-18T09:00:00-03:00"]
    ) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["last_reading_seen_at"] == "2026-12-18T09:00:00-03:00"
