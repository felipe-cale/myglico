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
import http.client
import json
import math
import os
import sys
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
DEFAULT_RETRY_BASE_DELAY = 0.5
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


def _is_retryable_request_error(exc: MyGlicoError) -> bool:
    if exc.is_network_error:
        return True
    return exc.status in RETRYABLE_HTTP_STATUSES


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
        self._sleep_fn = sleep_fn

    # -- transport ---------------------------------------------------------
    def _authorize(self, request: urllib.request.Request) -> None:
        env_token = os.environ.get("MYGLICO_TOKEN", "").strip()
        if self.auth == "env" or (self.auth == "auto" and env_token):
            if not env_token:
                raise MyGlicoError(
                    "MYGLICO_TOKEN is not set; inject it from a secret store or "
                    "use the Muse custom.myglico connection"
                )
            request.add_header("Authorization", f"Bearer {env_token}")
            return
        # Muse: surrogate credential; the real token is swapped in on
        # approved egress to the registered host and never seen here.
        if self.auth in {"auto", "muse"}:
            if MUSE_DYNAMIC_CREDENTIALS_DIR not in sys.path:
                sys.path.insert(0, MUSE_DYNAMIC_CREDENTIALS_DIR)
            try:
                from dynamic_credentials import DynamicCredentialError, add_surrogate_to_request
                add_surrogate_to_request(request, MUSE_CREDENTIAL, allowed_hosts=[self.host])
                return
            except ImportError as exc:
                if self.auth == "muse":
                    raise MyGlicoError(
                        "Muse dynamic credentials are unavailable; "
                        "set MYGLICO_TOKEN or run connect-start"
                    ) from exc
            except DynamicCredentialError as exc:
                if self.auth == "muse":
                    raise MyGlicoError(
                        "MyGlico is not connected in Muse yet (custom.myglico); "
                        "complete the secure API-key setup first"
                    ) from exc

        local_token = _read_local_token()
        if local_token:
            request.add_header("Authorization", f"Bearer {local_token}")
            return

        raise MyGlicoError(
            "MyGlico is not connected yet; run connect-start to generate an "
            "activation link, or set MYGLICO_TOKEN"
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
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                detail = parsed.get("detail") or (parsed.get("error") or {}).get("message")
            except (ValueError, AttributeError):
                pass
            retry_after = _parse_retry_after(
                exc.headers.get("Retry-After") if exc.headers else None
            )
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
        max_attempts = DEFAULT_RETRY_ATTEMPTS if effective_retry else 1
        for attempt in range(1, max_attempts + 1):
            try:
                return self._request_once(
                    method, url, data, authenticated=authenticated
                )
            except MyGlicoError as exc:
                if not effective_retry or not _is_retryable_request_error(exc):
                    raise
                if attempt >= max_attempts:
                    raise MyGlicoError(
                        f"{exc} (after {max_attempts} attempts)",
                        status=exc.status,
                        detail=exc.detail,
                        retry_after=exc.retry_after,
                        is_network_error=exc.is_network_error,
                    ) from exc
                delay = DEFAULT_RETRY_BASE_DELAY * (2 ** (attempt - 1))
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
            raise MyGlicoError(f"MyGlico tool {name} failed", detail=str(detail))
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

    def download_report(self, arguments: dict, out: str | None, *, force: bool) -> dict:
        info = self.call_tool("myglico_report_pdf", arguments)
        download_path = str(info.get("download_path") or "")
        parsed = urllib.parse.urlsplit(download_path)
        if parsed.scheme or parsed.netloc or parsed.path != "/api/integration/report.pdf":
            raise MyGlicoError("MyGlico returned an unexpected report download path")
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        _status, headers, raw = self._request("GET", path)
        if not raw.startswith(b"%PDF"):
            raise MyGlicoError("report download did not return a PDF")
        raw_name = info.get("filename")
        filename = Path(str(raw_name if raw_name is not None else "myglico-report.pdf")).name
        if not filename or filename in {".", ".."}:
            raise MyGlicoError("MyGlico returned an invalid report filename")
        destination = Path(out) if out else Path.cwd() / filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | getattr(os, "O_BINARY", 0)
            | (os.O_TRUNC if force else os.O_EXCL)
        )
        try:
            fd = os.open(destination, flags, 0o600)
        except FileExistsError as exc:
            raise MyGlicoError(f"{destination} already exists; pass --force to overwrite") from exc
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            try:
                os.fchmod(handle.fileno(), 0o600)
            except (AttributeError, OSError):
                pass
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
    sub.add_parser("connect-start", help="create a short-lived activation link and store token locally")
    sub.add_parser("connect-check", help="check whether the local/configured token is active")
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        client = Client(args.base_url, auth=args.auth)
        if args.command == "discovery":
            result = client.discovery()
        elif args.command == "connect-start":
            result = client.connect_start()
        elif args.command == "connect-check":
            result = client.connect_check()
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
