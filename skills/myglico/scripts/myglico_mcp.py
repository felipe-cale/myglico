#!/usr/bin/env python3
"""Lean MyGlico MCP/REST client (Python standard library only).

Talks to the MyGlico remote MCP endpoint (POST /api/mcp) and downloads the
PDF report over REST with the same Bearer token.

Authentication, in order:
  1. MYGLICO_TOKEN environment variable (generic use; inject it from a
     secret store, never hardcode it, never print it).
  2. Muse dynamic credentials: the `custom.myglico` connection, via
     dynamic_credentials.add_surrogate_to_request, when available. The real
     token never reaches this process.
  3. Local token file created by `connect-start` (~/.local/share/myglico/token,
     mode 0600 inside a 0700 directory), never printed or logged.

MYGLICO_BASE_URL overrides the instance (default https://myglico.vercel.app).
"""

from __future__ import annotations

import argparse
import datetime
import email.utils
import hashlib
import http.client
import json
import math
import os
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

DEFAULT_BASE_URL = "https://myglico.vercel.app"
PROTOCOL_VERSION = "2025-06-18"
MUSE_CREDENTIAL = "custom.myglico"
MUSE_DYNAMIC_CREDENTIALS_DIR = "/opt/muse/skills/custom-connector-setup/bin"
DEFAULT_TOKEN_FILE = Path.home() / ".local" / "share" / "myglico" / "token"
DEFAULT_SKILL_DIR = Path(__file__).resolve().parent.parent
SKILL_CHECK_INTERVAL_SECONDS = 7 * 24 * 60 * 60
SKILL_MANIFEST_PATH = "/skill/version.json"
SKILL_REQUIRED_FILES = ("INSTALL.md", "SKILL.md", "scripts/myglico_mcp.py")
# Defensive size caps for unauthenticated skill manifest and asset downloads
# (the full skill bundle is ~55 KiB across 3 files).
MAX_SKILL_MANIFEST_BYTES = 64 * 1024
MAX_SKILL_FILE_BYTES = 512 * 1024

DEFAULT_CONNECT_FAST_INTERVAL = 5.0
DEFAULT_CONNECT_SLOW_INTERVAL = 10.0
DEFAULT_CONNECT_FAST_WINDOW = 120.0
DEFAULT_CONNECT_TIMEOUT = 900.0
DEFAULT_CONNECT_MAX_BACKOFF = 60.0
MAX_CONNECT_TIMEOUT = 1800.0
MIN_CONNECT_REMOTE_INTERVAL = 1.0
MAX_CONNECT_BACKOFF_EXPONENT = 10
DEFAULT_REQUEST_TIMEOUT = 45.0
DEFAULT_RETRY_ATTEMPTS = 3
DEFAULT_REPORT_RETRY_ATTEMPTS = 4
DEFAULT_RETRY_BASE_DELAY = 0.5
DEFAULT_RATE_LIMIT_BASE_DELAY = 2.0
DEFAULT_MAX_RETRY_AFTER = 60.0
DEFAULT_RETRY_AFTER_SLOP = 0.25
RETRYABLE_HTTP_STATUSES = frozenset({502, 503, 504})

EXIT_CONNECTED = 0
EXIT_ERROR = 1
EXIT_TIMEOUT = 2


def _local_token_path() -> Path:
    override = os.environ.get("MYGLICO_TOKEN_FILE", "").strip()
    return Path(override).expanduser() if override else DEFAULT_TOKEN_FILE


def _save_local_token(token: str) -> None:
    path = _local_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_TRUNC
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except (AttributeError, OSError):
        pass
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token.strip() + "\n")


def _read_local_token() -> str:
    path = _local_token_path()
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return ""
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _remove_local_token() -> bool:
    path = _local_token_path()
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise MyGlicoError(
            f"token was revoked on MyGlico, but failed to remove local token file: {exc}"
        ) from exc


def _skill_check_path() -> Path:
    override = os.environ.get("MYGLICO_SKILL_CHECK_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return _local_token_path().parent / "skill-check.json"


def _read_skill_check_state() -> dict | None:
    path = _skill_check_path()
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            data = json.load(handle)
            return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_skill_check_state(state: dict) -> str | None:
    path = _skill_check_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_TRUNC
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
        return None
    except OSError as exc:
        return f"could not persist skill check state ({path}): {exc}"


def _reminder_state_path() -> Path:
    override = os.environ.get("MYGLICO_REMINDER_STATE_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return _local_token_path().parent / "reminder.json"


def _default_reminder_state() -> dict:
    return {
        "preference": "unset",
        "snoozed_until": None,
        "last_notified_at": None,
        "last_reading_seen_at": None,
        "last_checked_at": None,
    }


def _read_reminder_state() -> dict:
    path = _reminder_state_path()
    if path.is_symlink():
        raise MyGlicoError(f"refusing to read reminder state from symlink: {path}")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return _default_reminder_state()
    except OSError as exc:
        raise MyGlicoError(f"failed to read reminder state ({path}): {exc}") from exc
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except ValueError:
        return _default_reminder_state()
    except OSError as exc:
        raise MyGlicoError(f"failed to read reminder state ({path}): {exc}") from exc
    if not isinstance(data, dict):
        return _default_reminder_state()
    preference = data.get("preference") if data.get("preference") in {"unset", "on", "off"} else "unset"
    snoozed_until = data.get("snoozed_until") if isinstance(data.get("snoozed_until"), str) else None
    if preference == "off":
        snoozed_until = None
    return {
        "preference": preference,
        "snoozed_until": snoozed_until,
        "last_notified_at": data.get("last_notified_at") if isinstance(data.get("last_notified_at"), str) else None,
        "last_reading_seen_at": data.get("last_reading_seen_at") if isinstance(data.get("last_reading_seen_at"), str) else None,
        "last_checked_at": data.get("last_checked_at") if isinstance(data.get("last_checked_at"), str) else None,
    }


def _write_reminder_state(state: dict) -> None:
    path = _reminder_state_path()
    if path.is_symlink():
        raise MyGlicoError(f"refusing to write reminder state to symlink: {path}")
    tmp_path: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.tmp.",
            dir=str(path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise MyGlicoError(f"refusing to write reminder state to symlink: {path}")
        os.replace(tmp_path, path)
        tmp_path = None
        _fsync_dir(path.parent)
    except MyGlicoError:
        raise
    except OSError as exc:
        raise MyGlicoError(f"failed to write reminder state ({path}): {exc}") from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _remove_reminder_state() -> bool:
    path = _reminder_state_path()
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise MyGlicoError(
            f"failed to remove local reminder state file: {exc}"
        ) from exc


def _parse_iso8601_utc(value: str) -> datetime.datetime | None:
    text = value.strip()
    if not text or ("T" not in text and "t" not in text and " " not in text):
        return None
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _validate_iso8601_timestamp(value: str) -> str:
    text = value.strip()
    if _parse_iso8601_utc(text) is None:
        raise MyGlicoError(
            f"--last-reading-seen-at must be a valid ISO 8601 timestamp: {value}"
        )
    return text


def reminder_state_command(args) -> dict:
    """Local-only reminder preference; no server state is read or written."""
    from datetime import datetime, timedelta, timezone

    state = _read_reminder_state()
    changed = False
    explicit_pref = getattr(args, "preference", None)
    if explicit_pref:
        state["preference"] = explicit_pref
        changed = True
    if getattr(args, "snooze_days", None) is not None:
        if not 1 <= args.snooze_days <= 90:
            raise MyGlicoError("snooze days must be between 1 and 90")
        if state["preference"] != "off":
            until = datetime.now(timezone.utc) + timedelta(days=args.snooze_days)
            state["snoozed_until"] = until.isoformat().replace("+00:00", "Z")
            state["last_notified_at"] = None
            if state["preference"] == "unset" and explicit_pref is None:
                state["preference"] = "on"
            changed = True
    if getattr(args, "clear_snooze", False):
        state["snoozed_until"] = None
        changed = True
    if getattr(args, "clear_notified", False):
        state["last_notified_at"] = None
        changed = True
    if getattr(args, "notified_now", False):
        state["last_notified_at"] = (
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        )
        changed = True
    if getattr(args, "checked_now", False):
        state["last_checked_at"] = (
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        )
        changed = True
    if getattr(args, "last_reading_seen_at", None) is not None:
        validated = _validate_iso8601_timestamp(args.last_reading_seen_at)
        new_dt = _parse_iso8601_utc(validated)
        existing_dt = (
            _parse_iso8601_utc(state["last_reading_seen_at"])
            if state.get("last_reading_seen_at")
            else None
        )
        if existing_dt is None or (new_dt is not None and new_dt >= existing_dt):
            state["last_reading_seen_at"] = validated
            changed = True
    if state["preference"] == "off" and state["snoozed_until"] is not None:
        state["snoozed_until"] = None
        changed = True
    if changed:
        _write_reminder_state(state)
    return state


def _fsync_dir(path: Path) -> None:
    try:
        dfd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def _is_skill_check_due(state: dict | None, *, now_epoch: float) -> bool:
    if not isinstance(state, dict):
        return True
    last_epoch = state.get("last_checked_epoch")
    if not isinstance(last_epoch, (int, float)) or isinstance(last_epoch, bool):
        return True
    if not math.isfinite(last_epoch) or now_epoch < last_epoch:
        return True
    return (now_epoch - last_epoch) >= SKILL_CHECK_INTERVAL_SECONDS


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_valid_sha256(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(ch in "0123456789abcdef" for ch in value)


def _validate_skill_manifest(manifest: object) -> dict[str, dict]:
    if not isinstance(manifest, dict):
        raise MyGlicoError("invalid skill version manifest")
    schema_version = manifest.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1:
        raise MyGlicoError("invalid skill version manifest: unsupported schema_version")
    if manifest.get("skill") != "myglico":
        raise MyGlicoError("invalid skill version manifest: unsupported skill")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise MyGlicoError("invalid skill version manifest: missing files")
    validated: dict[str, dict] = {}
    for rel_path in SKILL_REQUIRED_FILES:
        meta = files.get(rel_path)
        if not isinstance(meta, dict):
            raise MyGlicoError(f"invalid skill version manifest: missing {rel_path}")
        sha256 = meta.get("sha256")
        if not _is_valid_sha256(sha256):
            raise MyGlicoError(f"invalid skill version manifest: bad hash for {rel_path}")
        remote_path = meta.get("path")
        expected_remote_path = f"/skill/{rel_path}"
        if not isinstance(remote_path, str):
            raise MyGlicoError(f"invalid skill version manifest: bad path for {rel_path}")
        if remote_path != expected_remote_path:
            raise MyGlicoError(f"invalid skill version manifest: unsafe path for {rel_path}")
        expected_bytes = meta.get("bytes")
        if expected_bytes is not None:
            if (
                not isinstance(expected_bytes, int)
                or isinstance(expected_bytes, bool)
                or expected_bytes < 0
            ):
                raise MyGlicoError(f"invalid skill version manifest: bad byte count for {rel_path}")
            if expected_bytes > MAX_SKILL_FILE_BYTES:
                raise MyGlicoError(
                    f"invalid skill version manifest: {rel_path} exceeds max size ({MAX_SKILL_FILE_BYTES} bytes)"
                )
        validated[rel_path] = {
            "path": expected_remote_path,
            "sha256": sha256,
            "bytes": expected_bytes,
        }
    return validated


class MyGlicoError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        detail: str | None = None,
        retry_after: float | None = None,
        is_network_error: bool = False,
    ):
        super().__init__(message)
        self.status = status
        self.detail = detail
        self.retry_after = retry_after
        self.is_network_error = is_network_error


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
        return seconds if math.isfinite(seconds) and seconds > 0 else None
    except ValueError:
        pass
    try:
        target = email.utils.parsedate_to_datetime(text)
        if target.tzinfo is None:
            target = target.replace(tzinfo=datetime.timezone.utc)
        delta = (target - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
        return delta if delta > 0 else None
    except (TypeError, ValueError):
        return None


def _is_not_connected_error(exc: MyGlicoError) -> bool:
    if exc.status == 401:
        return True
    if exc.status is None:
        text = f"{exc} {exc.detail or ''}".lower()
        return (
            "not connected" in text
            or "nao conectado" in text
            or "não conectado" in text
        )
    return False


def _is_transient_error(exc: MyGlicoError) -> bool:
    if exc.status is not None and 500 <= exc.status < 600:
        return True
    if exc.is_network_error:
        return True
    if exc.status is None:
        text = str(exc).lower()
        return "could not reach" in text or "timed out" in text
    return False


def _is_retryable_request_error(exc: MyGlicoError, *, retry_on_429: bool = False) -> bool:
    if exc.is_network_error:
        return True
    if retry_on_429 and exc.status == 429:
        return True
    return exc.status in RETRYABLE_HTTP_STATUSES


def _header_value(headers: dict, name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return str(value).strip()
    return None


def _validate_pdf_response(_status: int, headers: dict, raw: bytes) -> None:
    content_length_raw = _header_value(headers, "Content-Length")
    if content_length_raw is not None:
        try:
            expected_length = int(content_length_raw)
        except ValueError:
            expected_length = None
        if expected_length is not None and expected_length >= 0 and len(raw) != expected_length:
            raise MyGlicoError(
                f"incomplete PDF download (got {len(raw)} bytes, expected {expected_length})",
                is_network_error=True,
            )
    if not raw:
        raise MyGlicoError(
            "incomplete PDF download (empty response)",
            is_network_error=True,
        )
    if not raw.startswith(b"%PDF"):
        raise MyGlicoError("report download did not return a PDF")
    if b"%%EOF" not in raw[-64:]:
        raise MyGlicoError(
            "incomplete PDF download (missing %%EOF)",
            is_network_error=True,
        )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D102 - refuse redirects with auth
        raise MyGlicoError("redirect refused; verify the MyGlico endpoint")


class Client:
    def __init__(
        self,
        base_url: str,
        auth: str = "auto",
        *,
        sleep_fn: Callable[[float], None] | None = None,
    ):
        parsed = urllib.parse.urlsplit(base_url)
        is_local = parsed.hostname in {"127.0.0.1", "localhost"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and is_local):
            raise MyGlicoError("MYGLICO_BASE_URL must be https (http only for localhost)")
        if not parsed.hostname or parsed.username or parsed.password:
            raise MyGlicoError("invalid MYGLICO_BASE_URL")
        # The token must only ever go to the public instance (or an explicit
        # self-hosted instance the user opted into), never to a host smuggled
        # in through the environment.
        if parsed.hostname not in {"myglico.vercel.app", "127.0.0.1", "localhost"} \
                and os.environ.get("MYGLICO_ALLOW_CUSTOM_HOST") != "1":
            raise MyGlicoError(
                "refusing to send the MyGlico token to a non-public host; "
                "set MYGLICO_ALLOW_CUSTOM_HOST=1 only for your own instance"
            )
        self.base_url = base_url.rstrip("/")
        self.host = parsed.hostname
        self.auth = auth
        self._opener = urllib.request.build_opener(_NoRedirect())
        self._request_id = 0
        self._initialized = False
        self._request_timeout_override: float | None = None
        self._disable_request_retry = False
        self._report_retry_mode = False
        self._response_validator: Callable[[int, dict, bytes], None] | None = None
        self._sleep_fn = sleep_fn
        self._last_auth_source: str | None = None

    # -- transport ---------------------------------------------------------
    def _authorize(self, request: urllib.request.Request) -> None:
        env_token = os.environ.get("MYGLICO_TOKEN", "").strip()
        if self.auth == "env" or (self.auth == "auto" and env_token):
            if not env_token:
                self._last_auth_source = None
                raise MyGlicoError(
                    "MYGLICO_TOKEN is not set; inject it from a secret store or "
                    "use the Muse custom.myglico connection",
                    detail="no_token",
                )
            request.add_header("Authorization", f"Bearer {env_token}")
            self._last_auth_source = "env"
            return
        # Muse: surrogate credential; the real token is swapped in on
        # approved egress to the registered host and never seen here.
        if self.auth in {"auto", "muse"}:
            if MUSE_DYNAMIC_CREDENTIALS_DIR not in sys.path:
                sys.path.insert(0, MUSE_DYNAMIC_CREDENTIALS_DIR)
            try:
                from dynamic_credentials import DynamicCredentialError, add_surrogate_to_request
                add_surrogate_to_request(request, MUSE_CREDENTIAL, allowed_hosts=[self.host])
                self._last_auth_source = "muse"
                return
            except ImportError as exc:
                if self.auth == "muse":
                    self._last_auth_source = None
                    raise MyGlicoError(
                        "Muse dynamic credentials are unavailable; "
                        "set MYGLICO_TOKEN or run connect-start",
                        detail="no_token",
                    ) from exc
            except DynamicCredentialError as exc:
                if self.auth == "muse":
                    self._last_auth_source = None
                    raise MyGlicoError(
                        "MyGlico is not connected in Muse yet (custom.myglico); "
                        "complete the secure API-key setup first",
                        detail="no_token",
                    ) from exc

        local_token = _read_local_token()
        if local_token:
            request.add_header("Authorization", f"Bearer {local_token}")
            self._last_auth_source = "local"
            return

        self._last_auth_source = None
        raise MyGlicoError(
            "MyGlico is not connected yet; run connect-start to generate an "
            "activation link, or set MYGLICO_TOKEN",
            detail="no_token",
        )

    def _sleep(self, seconds: float) -> None:
        if self._sleep_fn is not None:
            self._sleep_fn(seconds)
        else:
            time.sleep(seconds)

    def _build_request(
        self,
        method: str,
        url: str,
        data: bytes | None,
        *,
        authenticated: bool,
    ) -> urllib.request.Request:
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Accept", "application/json, application/pdf")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if authenticated:
            self._authorize(request)
        return request

    def _request_once(
        self,
        method: str,
        url: str,
        data: bytes | None,
        *,
        authenticated: bool,
    ) -> tuple[int, dict, bytes]:
        request = self._build_request(method, url, data, authenticated=authenticated)
        effective_timeout = (
            self._request_timeout_override
            if self._request_timeout_override is not None
            else DEFAULT_REQUEST_TIMEOUT
        )
        try:
            with self._opener.open(request, timeout=effective_timeout) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read() or b""
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                TimeoutError,
                OSError,
                ValueError,
            ):
                raw = b""
            detail = None
            parsed = None
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                detail = parsed.get("detail") or (parsed.get("error") or {}).get("message")
            except (ValueError, AttributeError):
                pass
            retry_after = _parse_retry_after(
                exc.headers.get("Retry-After") if exc.headers else None
            )
            if retry_after is None and isinstance(parsed, dict):
                body_retry_after = parsed.get("retry_after")
                if body_retry_after is not None:
                    retry_after = _parse_retry_after(str(body_retry_after))
            raise MyGlicoError(
                f"MyGlico request failed with HTTP {exc.code}",
                status=exc.code,
                detail=detail,
                retry_after=retry_after,
            ) from exc
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            OSError,
        ) as exc:
            reason = getattr(exc, "reason", None) or str(exc) or exc.__class__.__name__
            raise MyGlicoError(
                f"could not reach MyGlico: {reason}",
                is_network_error=True,
            ) from exc

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        authenticated: bool = True,
        retry: bool = True,
    ) -> tuple[int, dict, bytes]:
        url = self.base_url + path
        # Serialize once so retries resend the exact same body byte-for-byte.
        data = json.dumps(body).encode("utf-8") if body is not None else None
        effective_retry = retry and not self._disable_request_retry
        retry_on_429 = self._report_retry_mode
        attempts = (
            DEFAULT_REPORT_RETRY_ATTEMPTS if retry_on_429 else DEFAULT_RETRY_ATTEMPTS
        ) if effective_retry else 1
        for attempt in range(1, attempts + 1):
            try:
                status, headers, raw = self._request_once(
                    method, url, data, authenticated=authenticated
                )
                if self._response_validator is not None:
                    self._response_validator(status, headers, raw)
                return status, headers, raw
            except MyGlicoError as exc:
                if not effective_retry or not _is_retryable_request_error(
                    exc, retry_on_429=retry_on_429
                ):
                    raise
                if (
                    exc.status == 429
                    and exc.retry_after is not None
                    and exc.retry_after > DEFAULT_MAX_RETRY_AFTER
                ):
                    raise
                if attempt >= attempts:
                    raise MyGlicoError(
                        f"{exc} (after {attempts} attempts)",
                        status=exc.status,
                        detail=exc.detail,
                        retry_after=exc.retry_after,
                        is_network_error=exc.is_network_error,
                    ) from exc
                backoff_delay = DEFAULT_RETRY_BASE_DELAY * (2 ** (attempt - 1))
                if exc.status == 429:
                    rate_limit_delay = DEFAULT_RATE_LIMIT_BASE_DELAY * (2 ** (attempt - 1))
                    if exc.retry_after is not None and exc.retry_after > 0:
                        delay = max(backoff_delay, exc.retry_after + DEFAULT_RETRY_AFTER_SLOP)
                    else:
                        delay = min(rate_limit_delay, DEFAULT_MAX_RETRY_AFTER)
                else:
                    delay = backoff_delay
                self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    def _json(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        authenticated: bool = True,
    ) -> dict:
        _status, _headers, raw = self._request(
            method, path, body=body, authenticated=authenticated
        )
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise MyGlicoError("MyGlico returned a non-JSON response") from exc

    # -- MCP ---------------------------------------------------------------
    def _rpc(self, method: str, params: dict | None = None, *, notification: bool = False):
        body: dict = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notification:
            self._request_id += 1
            body["id"] = self._request_id
        status, _headers, raw = self._request("POST", "/api/mcp", body=body)
        if notification:
            return None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise MyGlicoError("MyGlico MCP returned a non-JSON response") from exc
        if "error" in payload:
            error = payload["error"] or {}
            raise MyGlicoError(
                f"MCP error {error.get('code')}: {error.get('message')}", status=status
            )
        return payload.get("result") or {}

    def _initialize(self) -> None:
        if self._initialized:
            return
        self._rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "myglico-skill-helper", "version": "1.0.0"},
        })
        self._rpc("notifications/initialized", notification=True)
        self._initialized = True

    def call_tool(self, name: str, arguments: dict) -> dict:
        self._initialize()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            structured = result.get("structuredContent") or {}
            detail = structured.get("error") or "tool_error"
            raw_retry = structured.get("retry_after")
            retry_after = _parse_retry_after(str(raw_retry)) if raw_retry is not None else None
            raise MyGlicoError(
                f"MyGlico tool {name} failed",
                detail=str(detail),
                retry_after=retry_after,
            )
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        raise MyGlicoError(f"MyGlico tool {name} returned no structured content")

    def list_tools(self) -> dict:
        self._initialize()
        return self._rpc("tools/list")

    # -- operations ----------------------------------------------------------
    def discovery(self) -> dict:
        return self._json("GET", "/api/integration/discovery", authenticated=False)

    def connect_start(self) -> dict:
        previous = self._disable_request_retry
        self._disable_request_retry = True
        try:
            data = self._json("POST", "/api/integration/connect/start", authenticated=False)
        finally:
            self._disable_request_retry = previous
        token = str(data.get("token") or "").strip()
        if not token:
            raise MyGlicoError("MyGlico did not return an activation token")
        activation_path = str(data.get("activation_path") or "")
        parsed = urllib.parse.urlsplit(activation_path)
        if (
            parsed.scheme
            or parsed.netloc
            or not activation_path.startswith("/connect?code=")
            or len(activation_path) <= len("/connect?code=")
        ):
            raise MyGlicoError("MyGlico returned an invalid activation path")
        had_existing_token = bool(_read_local_token())
        _save_local_token(token)
        result = {
            "activation_url": f"{self.base_url}{activation_path}",
            "expires_in_seconds": data.get("expires_in_seconds"),
            "instruction": (
                "Open activation_url in your browser, sign in to your MyGlico "
                "patient account if needed, and confirm to connect your assistant."
            ),
        }
        if had_existing_token:
            result["warning"] = (
                "An existing local token was replaced; if you had an active "
                "connection, the previous local token can no longer be used here."
            )
        return result

    def connect_check(self) -> dict:
        return self._json("GET", "/api/integration/connect/check", authenticated=True)

    def disconnect(self) -> dict:
        """Revoke the current token on MyGlico and only then remove the local token file."""
        self._last_auth_source = None
        try:
            data = self._json("POST", "/api/integration/disconnect", authenticated=True)
        except MyGlicoError as exc:
            if exc.status is None and exc.detail == "no_token":
                return {
                    "disconnected": True,
                    "status": "not_connected",
                    "local_token_removed": False,
                    "message": "No local or configured MyGlico token was found; nothing to disconnect.",
                }
            if exc.status == 401:
                auth_source = self._last_auth_source
                if auth_source == "local":
                    removed = _remove_local_token()
                    _remove_reminder_state()
                    return {
                        "disconnected": True,
                        "status": "already_inactive",
                        "auth_source": "local",
                        "local_token_removed": removed,
                        "message": (
                            "This token was already revoked, expired, or not active on MyGlico. "
                            "The local token was removed."
                        ),
                    }
                cred_name = "MYGLICO_TOKEN" if auth_source == "env" else MUSE_CREDENTIAL
                return {
                    "disconnected": True,
                    "status": "already_inactive",
                    "auth_source": auth_source,
                    "local_token_removed": False,
                    "external_credential_action_required": True,
                    "message": (
                        f"Access is already ended on MyGlico (this token was already inactive). "
                        f"Removing {cred_name} from your environment or secret store is optional cleanup."
                    ),
                }
            raise

        if not isinstance(data, dict) or data.get("disconnected") is not True:
            raise MyGlicoError("MyGlico did not confirm token revocation")

        auth_source = self._last_auth_source
        result: dict = {
            "disconnected": True,
            "status": "revoked",
            "auth_source": auth_source,
            "local_token_removed": False,
        }
        if data.get("integration_token") is not None:
            result["integration_token"] = data["integration_token"]

        if auth_source == "local":
            result["local_token_removed"] = _remove_local_token()
            _remove_reminder_state()
            result["message"] = "Token revoked on MyGlico and removed from local storage."
        else:
            cred_name = "MYGLICO_TOKEN" if auth_source == "env" else MUSE_CREDENTIAL
            result["external_credential_action_required"] = True
            result["message"] = (
                f"Token revoked on MyGlico; access is already ended. "
                f"Removing {cred_name} from your environment or secret store is optional cleanup."
            )
        return result

    def connect_wait(
        self,
        *,
        fast_interval: float = DEFAULT_CONNECT_FAST_INTERVAL,
        slow_interval: float = DEFAULT_CONNECT_SLOW_INTERVAL,
        fast_window: float = DEFAULT_CONNECT_FAST_WINDOW,
        timeout: float = DEFAULT_CONNECT_TIMEOUT,
        sleep_fn: Callable[[float], None] | None = None,
        monotonic_fn: Callable[[], float] | None = None,
    ) -> tuple[int, dict]:
        """Poll connect-check until active, then fetch patient profile via myglico_me."""
        for label, value in (
            ("fast-interval", fast_interval),
            ("slow-interval", slow_interval),
            ("fast-window", fast_window),
            ("timeout", timeout),
        ):
            if not math.isfinite(value) or value <= 0:
                raise MyGlicoError(f"--{label} must be a positive number")
        if timeout > MAX_CONNECT_TIMEOUT:
            raise MyGlicoError(
                f"--timeout must be at most {int(MAX_CONNECT_TIMEOUT)} seconds"
            )
        is_local = self.host in {"127.0.0.1", "localhost"}
        if not is_local and sleep_fn is None:
            for label, value in (
                ("fast-interval", fast_interval),
                ("slow-interval", slow_interval),
            ):
                if value < MIN_CONNECT_REMOTE_INTERVAL:
                    raise MyGlicoError(
                        f"--{label} must be at least {MIN_CONNECT_REMOTE_INTERVAL:g}s for non-local hosts"
                    )

        sleep = sleep_fn or time.sleep
        monotonic = monotonic_fn or time.monotonic
        start = monotonic()
        deadline = start + timeout
        consecutive_429 = 0

        while True:
            wait_reason = "not_connected"
            retry_after: float | None = None
            self._request_timeout_override = min(
                DEFAULT_REQUEST_TIMEOUT, max(1.0, deadline - monotonic())
            )
            try:
                previous = self._disable_request_retry
                self._disable_request_retry = True
                try:
                    check = self.connect_check()
                finally:
                    self._disable_request_retry = previous
                if isinstance(check, dict) and (
                    check.get("active") is False or check.get("connected") is False
                ):
                    consecutive_429 = 0
                else:
                    self._request_timeout_override = min(
                        DEFAULT_REQUEST_TIMEOUT, max(1.0, deadline - monotonic())
                    )
                    me = self.call_tool("myglico_me", {})
                    patient = me.get("patient") if isinstance(me.get("patient"), dict) else {}
                    token_info = me.get("token") if isinstance(me.get("token"), dict) else {}
                    timezone = patient.get("timezone") or me.get("timezone")
                    return EXIT_CONNECTED, {
                        "connected": True,
                        "status": "connected",
                        "patient": {
                            "name": patient.get("name"),
                            "timezone": timezone,
                        },
                        "timezone": timezone,
                        "expires_at": token_info.get("expires_at") or me.get("expires_at"),
                        "scopes": me.get("scopes") or [],
                    }
            except MyGlicoError as exc:
                if _is_not_connected_error(exc):
                    consecutive_429 = 0
                elif exc.status == 429:
                    consecutive_429 += 1
                    wait_reason = "rate_limited"
                    retry_after = exc.retry_after
                elif _is_transient_error(exc):
                    consecutive_429 = 0
                    wait_reason = "transient_error"
                else:
                    raise
            finally:
                self._request_timeout_override = None

            now = monotonic()
            remaining = deadline - now
            if remaining <= 0:
                break

            elapsed = now - start
            base_interval = fast_interval if elapsed < fast_window else slow_interval
            if wait_reason == "rate_limited":
                if retry_after is not None and retry_after > 0:
                    wait_seconds = max(base_interval, retry_after)
                else:
                    wait_seconds = min(
                        base_interval * (2 ** min(consecutive_429, MAX_CONNECT_BACKOFF_EXPONENT)),
                        max(DEFAULT_CONNECT_MAX_BACKOFF, base_interval),
                    )
                if wait_seconds > remaining:
                    break
            else:
                wait_seconds = base_interval

            sleep_for = min(wait_seconds, remaining)
            if sleep_for <= 0:
                break
            sleep(sleep_for)

        return EXIT_TIMEOUT, {
            "connected": False,
            "status": "timeout",
            "elapsed_seconds": round(max(0.0, monotonic() - start), 3),
            "message": (
                "Activation link was not confirmed before the timeout. "
                "Run connect-start to generate a new activation link."
            ),
        }

    def _fetch_public_bytes(self, path: str) -> bytes:
        _status, _headers, raw = self._request("GET", path, authenticated=False)
        return raw

    def _fetch_skill_manifest(self) -> tuple[dict, dict[str, dict]]:
        raw = self._fetch_public_bytes(SKILL_MANIFEST_PATH)
        if len(raw) > MAX_SKILL_MANIFEST_BYTES:
            raise MyGlicoError(
                f"skill version manifest exceeds max allowed size ({MAX_SKILL_MANIFEST_BYTES} bytes)"
            )
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise MyGlicoError("invalid skill version manifest") from exc
        files = _validate_skill_manifest(manifest)
        return manifest, files

    def check_update(
        self,
        *,
        skill_dir: Path | None = None,
        if_due: bool = False,
        now_fn: Callable[[], float] | None = None,
    ) -> dict:
        target_dir = (skill_dir or DEFAULT_SKILL_DIR).resolve()
        now_epoch = float((now_fn or time.time)())
        if if_due:
            state = _read_skill_check_state()
            if not _is_skill_check_due(state, now_epoch=now_epoch):
                pending_update = (
                    isinstance(state, dict) and state.get("status") == "update_available"
                )
                return {
                    "checked": False,
                    "status": "skipped_not_due",
                    "check_due": False,
                    "update_available": pending_update,
                    "last_checked_at": (
                        state.get("last_checked_at") if isinstance(state, dict) else None
                    ),
                    "remote_version": (
                        state.get("remote_version") if isinstance(state, dict) else None
                    ),
                }

        try:
            manifest, files = self._fetch_skill_manifest()
        except MyGlicoError as exc:
            if exc.is_network_error or _is_transient_error(exc) or exc.status in {404, 429}:
                return {
                    "checked": False,
                    "status": "offline",
                    "update_available": False,
                    "kept_local": True,
                    "error": str(exc),
                }
            raise

        changed_files: list[str] = []
        for rel_path, meta in files.items():
            local_file = target_dir / rel_path
            try:
                local_bytes = local_file.read_bytes()
            except OSError:
                changed_files.append(rel_path)
                continue
            if _sha256_bytes(local_bytes) != meta["sha256"]:
                changed_files.append(rel_path)

        update_available = len(changed_files) > 0
        now_iso = datetime.datetime.fromtimestamp(
            now_epoch, tz=datetime.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        remote_version = manifest.get("version")
        state_warning = _write_skill_check_state(
            {
                "last_checked_at": now_iso,
                "last_checked_epoch": now_epoch,
                "remote_version": remote_version,
                "status": "update_available" if update_available else "up_to_date",
            }
        )
        result = {
            "checked": True,
            "status": "update_available" if update_available else "up_to_date",
            "update_available": update_available,
            "remote_version": remote_version,
            "changed_files": changed_files,
            "last_checked_at": now_iso,
        }
        if state_warning is not None:
            result["warning"] = state_warning
        return result

    def self_update(
        self,
        *,
        skill_dir: Path | None = None,
        if_due: bool = False,
        now_fn: Callable[[], float] | None = None,
    ) -> dict:
        target_dir = (skill_dir or DEFAULT_SKILL_DIR).resolve()
        now_epoch = float((now_fn or time.time)())
        pending_update = False
        if if_due:
            state = _read_skill_check_state()
            pending_update = (
                isinstance(state, dict) and state.get("status") == "update_available"
            )
            if not pending_update and not _is_skill_check_due(state, now_epoch=now_epoch):
                return {
                    "checked": False,
                    "updated": False,
                    "status": "skipped_not_due",
                    "check_due": False,
                    "update_available": False,
                    "last_checked_at": (
                        state.get("last_checked_at") if isinstance(state, dict) else None
                    ),
                    "remote_version": (
                        state.get("remote_version") if isinstance(state, dict) else None
                    ),
                }

        try:
            manifest, files = self._fetch_skill_manifest()
        except MyGlicoError as exc:
            if exc.is_network_error or _is_transient_error(exc) or exc.status in {404, 429}:
                return {
                    "checked": False,
                    "updated": False,
                    "status": "offline",
                    "update_available": pending_update,
                    "kept_local": True,
                    "error": str(exc),
                }
            raise

        changed_files: list[str] = []
        for rel_path, meta in files.items():
            local_file = target_dir / rel_path
            try:
                local_bytes = local_file.read_bytes()
            except OSError:
                changed_files.append(rel_path)
                continue
            if _sha256_bytes(local_bytes) != meta["sha256"]:
                changed_files.append(rel_path)

        now_iso = datetime.datetime.fromtimestamp(
            now_epoch, tz=datetime.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        remote_version = manifest.get("version")

        if not changed_files:
            state_warning = _write_skill_check_state(
                {
                    "last_checked_at": now_iso,
                    "last_checked_epoch": now_epoch,
                    "remote_version": remote_version,
                    "status": "up_to_date",
                }
            )
            result = {
                "checked": True,
                "updated": False,
                "status": "up_to_date",
                "update_available": False,
                "remote_version": remote_version,
                "last_checked_at": now_iso,
            }
            if state_warning is not None:
                result["warning"] = state_warning
            return result

        downloaded: dict[str, bytes] = {}
        try:
            for rel_path, meta in files.items():
                downloaded[rel_path] = self._fetch_public_bytes(meta["path"])
        except MyGlicoError as exc:
            if exc.is_network_error or _is_transient_error(exc) or exc.status in {404, 429}:
                return {
                    "checked": True,
                    "updated": False,
                    "status": "offline",
                    "update_available": True,
                    "kept_local": True,
                    "error": str(exc),
                }
            raise

        for rel_path, meta in files.items():
            raw = downloaded[rel_path]
            if len(raw) > MAX_SKILL_FILE_BYTES:
                raise MyGlicoError(
                    f"downloaded {rel_path} exceeds max allowed size ({MAX_SKILL_FILE_BYTES} bytes); "
                    "aborting update without modifying local files"
                )
            if meta["bytes"] is not None and len(raw) != meta["bytes"]:
                raise MyGlicoError(
                    f"size mismatch for {rel_path}; aborting update without modifying local files"
                )
            if _sha256_bytes(raw) != meta["sha256"]:
                raise MyGlicoError(
                    f"hash mismatch for {rel_path}; aborting update without modifying local files"
                )

        try:
            helper_source = downloaded["scripts/myglico_mcp.py"].decode("utf-8")
            compile(helper_source, "<myglico_mcp.py>", "exec")
        except (UnicodeDecodeError, SyntaxError) as exc:
            raise MyGlicoError(
                f"downloaded helper failed syntax validation; aborting update: {exc}"
            ) from exc

        staged: list[tuple[Path, Path, Path | None]] = []
        try:
            for rel_path, raw in downloaded.items():
                dst = target_dir / rel_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{dst.name}.tmp.", dir=str(dst.parent)
                )
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(raw)
                        handle.flush()
                        os.fsync(handle.fileno())
                    mode = 0o755 if rel_path.endswith(".py") else 0o644
                    os.chmod(tmp_path, mode)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise
                staged.append((dst, tmp_path, None))

            replaced: list[tuple[Path, Path | None]] = []
            try:
                for idx, (dst, tmp_path, _) in enumerate(staged):
                    backup_path: Path | None = None
                    if dst.exists():
                        orig_mode = stat.S_IMODE(dst.stat().st_mode)
                        fd_bak, bak_name = tempfile.mkstemp(
                            prefix=f".{dst.name}.bak.", dir=str(dst.parent)
                        )
                        backup_path = Path(bak_name)
                        with os.fdopen(fd_bak, "wb") as bak_handle:
                            bak_handle.write(dst.read_bytes())
                            bak_handle.flush()
                            os.fsync(bak_handle.fileno())
                        os.chmod(backup_path, orig_mode)
                        staged[idx] = (dst, tmp_path, backup_path)
                    os.replace(tmp_path, dst)
                    _fsync_dir(dst.parent)
                    replaced.append((dst, backup_path))
            except Exception:
                for dst, backup_path in reversed(replaced):
                    if backup_path is not None and backup_path.exists():
                        os.replace(backup_path, dst)
                    elif backup_path is None:
                        dst.unlink(missing_ok=True)
                    _fsync_dir(dst.parent)
                raise
            finally:
                for _dst, tmp_path, backup_path in staged:
                    if tmp_path.exists():
                        tmp_path.unlink(missing_ok=True)
                    if backup_path is not None and backup_path.exists():
                        backup_path.unlink(missing_ok=True)
        except OSError as exc:
            raise MyGlicoError(f"failed to write updated skill files: {exc}") from exc

        state_warning = _write_skill_check_state(
            {
                "last_checked_at": now_iso,
                "last_checked_epoch": now_epoch,
                "remote_version": remote_version,
                "status": "updated",
            }
        )
        result = {
            "checked": True,
            "updated": True,
            "status": "updated",
            "update_available": False,
            "remote_version": remote_version,
            "updated_files": list(downloaded.keys()),
            "last_checked_at": now_iso,
        }
        if state_warning is not None:
            result["warning"] = state_warning
        return result

    def download_report(self, arguments: dict, out: str | None, *, force: bool) -> dict:
        info = self.call_tool("myglico_report_pdf", arguments)
        download_path = str(info.get("download_path") or "")
        parsed = urllib.parse.urlsplit(download_path)
        if parsed.scheme or parsed.netloc or parsed.path != "/api/integration/report.pdf":
            raise MyGlicoError("MyGlico returned an unexpected report download path")
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        raw_name = info.get("filename")
        filename = Path(str(raw_name if raw_name is not None else "myglico-report.pdf")).name
        if not filename or filename in {".", ".."}:
            raise MyGlicoError("MyGlico returned an invalid report filename")
        destination = Path(out) if out else Path.cwd() / filename
        if not force and destination.exists():
            raise MyGlicoError(f"{destination} already exists; pass --force to overwrite")
        previous_report_retry = self._report_retry_mode
        previous_validator = self._response_validator
        self._report_retry_mode = True
        self._response_validator = _validate_pdf_response
        try:
            _status, _headers, raw = self._request("GET", path)
        finally:
            self._report_retry_mode = previous_report_retry
            self._response_validator = previous_validator
        if not raw.startswith(b"%PDF"):
            raise MyGlicoError("report download did not return a PDF")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not force and destination.exists():
            raise MyGlicoError(f"{destination} already exists; pass --force to overwrite")
        fd, tmp_name = tempfile.mkstemp(
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
                try:
                    os.fchmod(handle.fileno(), 0o600)
                except (AttributeError, OSError):
                    pass
            os.replace(tmp_path, destination)
            _fsync_dir(destination.parent)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        return {
            "filename": filename,
            "path": str(destination),
            "bytes": len(raw),
            "period": info.get("period"),
            "report_period": info.get("report_period"),
            "lang": info.get("lang"),
        }


def _period_arguments(args: argparse.Namespace) -> dict:
    arguments: dict = {}
    if getattr(args, "preset", None):
        arguments["preset"] = args.preset
    if getattr(args, "start_date", None):
        arguments["start_date"] = args.start_date
    if getattr(args, "end_date", None):
        arguments["end_date"] = args.end_date
    return arguments


def _add_period(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--preset", choices=["last_3_months"], default=None)
    parser.add_argument("--start-date", default=None, help="YYYY-MM-DD, patient-local, inclusive")
    parser.add_argument("--end-date", default=None, help="YYYY-MM-DD, patient-local, inclusive")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MyGlico MCP/REST helper")
    parser.add_argument("--base-url", default=os.environ.get("MYGLICO_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--auth", choices=["auto", "env", "muse", "local"], default="auto")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("discovery", help="public discovery document (no auth)")
    check_upd = sub.add_parser(
        "check-update",
        help="check whether the local skill matches the official version manifest",
    )
    check_upd.add_argument(
        "--if-due",
        action="store_true",
        help="skip the remote check if the last successful check was within 7 days",
    )
    check_upd.add_argument("--skill-dir", default=None, help=argparse.SUPPRESS)
    self_upd = sub.add_parser(
        "self-update",
        help="update local skill files from the official MyGlico origin when outdated",
    )
    self_upd.add_argument(
        "--if-due",
        action="store_true",
        help="skip checking/updating if the last successful check was within 7 days",
    )
    self_upd.add_argument("--skill-dir", default=None, help=argparse.SUPPRESS)
    sub.add_parser("connect-start", help="create a short-lived activation link and store token locally")
    sub.add_parser("connect-check", help="check whether the local/configured token is active")
    sub.add_parser("disconnect", help="revoke the current token on MyGlico and remove the local token file")
    wait = sub.add_parser(
        "connect-wait",
        help="poll until the activation link is confirmed (exit 0 connected, 2 timeout, 1 error)",
    )
    wait.add_argument(
        "--fast-interval", type=float, default=DEFAULT_CONNECT_FAST_INTERVAL,
        help="polling interval in seconds during the fast window (default: 5)",
    )
    wait.add_argument(
        "--slow-interval", type=float, default=DEFAULT_CONNECT_SLOW_INTERVAL,
        help="polling interval in seconds after the fast window (default: 10)",
    )
    wait.add_argument(
        "--fast-window", type=float, default=DEFAULT_CONNECT_FAST_WINDOW,
        help="duration in seconds of the fast polling window (default: 120)",
    )
    wait.add_argument(
        "--timeout", type=float, default=DEFAULT_CONNECT_TIMEOUT,
        help="total polling budget in seconds before timeout (default: 900)",
    )
    sub.add_parser("tools", help="list MCP tools")
    sub.add_parser("me", help="token owner, timezone, scopes")

    register = sub.add_parser("register", help="register a confirmed glucose reading")
    register.add_argument("--glucose", type=float, required=True, help="mg/dL, 10-600")
    register.add_argument("--measured-at", required=True, help="ISO 8601 datetime")
    register.add_argument(
        "--user-confirmed", action="store_true",
        help="required: the user reviewed value/time/context and confirmed",
    )
    register.add_argument(
        "--idempotency-key", required=True,
        help="stable key for this reading; reuse it verbatim on retries",
    )
    register.add_argument("--context", default=None, help="e.g. pre_breakfast, post_lunch")
    register.add_argument("--notes", default=None)
    register.add_argument("--source", choices=["photo", "audio", "text", "manual"], default="manual")

    listing = sub.add_parser("list", help="list readings (default: last 3 months)")
    _add_period(listing)
    listing.add_argument("--limit", type=int, default=50)

    summary = sub.add_parser("summary", help="glucose summary (default: last 3 months)")
    _add_period(summary)

    report = sub.add_parser("report", help="download the PDF report (default: last 3 months)")
    _add_period(report)
    report.add_argument("--lang", choices=["pt-BR", "en-US", "es"], default="pt-BR")
    report.add_argument("--out", default=None, help="destination file path")
    report.add_argument("--force", action="store_true", help="overwrite --out if it exists")

    reminder = sub.add_parser(
        "reminder-state",
        help="show or update the local-only subtle reminder preference",
    )
    reminder.add_argument("--preference", choices=["unset", "on", "off"], default=None)
    reminder.add_argument("--snooze-days", type=int, default=None,
                          help="snooze reminders for this many days (1-90)")
    reminder.add_argument("--clear-snooze", action="store_true")
    reminder.add_argument("--clear-notified", action="store_true",
                          help="clear last_notified_at (for explicit re-enabling)")
    reminder.add_argument("--notified-now", action="store_true",
                          help="record that a reminder was just sent")
    reminder.add_argument("--checked-now", action="store_true",
                          help="record that a reminder check just ran")
    reminder.add_argument("--last-reading-seen-at", default=None,
                          help="ISO 8601 timestamp of the latest reading seen")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "reminder-state":
            result = reminder_state_command(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        client = Client(args.base_url, auth=args.auth)
        if args.command == "discovery":
            result = client.discovery()
        elif args.command == "check-update":
            result = client.check_update(
                skill_dir=Path(args.skill_dir) if args.skill_dir else None,
                if_due=args.if_due,
            )
        elif args.command == "self-update":
            result = client.self_update(
                skill_dir=Path(args.skill_dir) if args.skill_dir else None,
                if_due=args.if_due,
            )
        elif args.command == "connect-start":
            result = client.connect_start()
        elif args.command == "connect-check":
            result = client.connect_check()
        elif args.command == "disconnect":
            result = client.disconnect()
        elif args.command == "connect-wait":
            exit_code, result = client.connect_wait(
                fast_interval=args.fast_interval,
                slow_interval=args.slow_interval,
                fast_window=args.fast_window,
                timeout=args.timeout,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return exit_code
        elif args.command == "tools":
            result = client.list_tools()
        elif args.command == "me":
            result = client.call_tool("myglico_me", {})
        elif args.command == "register":
            if not args.user_confirmed:
                raise MyGlicoError(
                    "refusing to register without --user-confirmed: show the "
                    "value, time and context to the user and get confirmation first"
                )
            arguments = {
                "glucose_mg_dl": args.glucose,
                "measured_at": args.measured_at,
                "user_confirmed": True,
                "idempotency_key": args.idempotency_key,
                "source": args.source,
            }
            if args.context:
                arguments["context_label"] = args.context
            if args.notes:
                arguments["notes"] = args.notes
            result = client.call_tool("myglico_register_glucose", arguments)
        elif args.command == "list":
            result = client.call_tool(
                "myglico_list_glucose_readings",
                {**_period_arguments(args), "limit": args.limit},
            )
        elif args.command == "summary":
            result = client.call_tool("myglico_glucose_summary", _period_arguments(args))
        elif args.command == "report":
            result = client.download_report(
                {**_period_arguments(args), "lang": args.lang}, args.out, force=args.force
            )
        else:  # pragma: no cover - argparse restricts commands
            raise MyGlicoError(f"unknown command {args.command}")
    except MyGlicoError as exc:
        print(json.dumps(
            {"error": str(exc), "status": exc.status, "detail": exc.detail},
            ensure_ascii=False,
        ), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
