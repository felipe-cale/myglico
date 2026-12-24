"""Small per-process fixed-window request limiter for abuse-sensitive endpoints."""

from __future__ import annotations

from collections import defaultdict, deque
from hashlib import sha256
import math
from threading import Lock
from time import monotonic


_WINDOW_SECONDS = 60.0
_RULES = {"login": 10, "doctor_search": 30, "doctor_link_request": 10,
          "integration_api": 120, "integration_auth_fail": 20,
          "integration_token_create": 20,
          "integration_connect_start": 20,
          "integration_connect_status": 60,
          "integration_connect_activate": 20,
          "integration_connect_check": 60,
          "integration_disconnect": 20,
          "integration_write": 60, "integration_report": 10,
          "integration_report_prepare": 30,
          "fhir_export": 10}
_attempts: dict[str, deque[float]] = defaultdict(deque)
_lock = Lock()


def consume(scope: str, ip_address: str, identity: str) -> tuple[bool, int]:
    """Consume one attempt; return (allowed, retry_after_seconds)."""
    limit = _RULES[scope]
    # A shared NAT should not make unrelated accounts compete for one bucket.
    # The account bucket still caps brute force across IPs, while the pair
    # bucket prevents one source from hammering the same account.
    tokens = (
        sha256(f"{scope}\0ip_identity\0{ip_address}\0{identity}".encode("utf-8")).hexdigest(),
        sha256(f"{scope}\0identity\0{identity}".encode("utf-8")).hexdigest(),
    )
    now = monotonic()
    with _lock:
        active = []
        for token in tokens:
            attempts = _attempts[token]
            while attempts and now - attempts[0] >= _WINDOW_SECONDS:
                attempts.popleft()
            active.append((token, attempts))
        blocked = [attempts for _, attempts in active if len(attempts) >= limit]
        if blocked:
            oldest = min(attempts[0] for attempts in blocked)
            return False, max(1, math.ceil(_WINDOW_SECONDS - (now - oldest)))
        for _, attempts in active:
            attempts.append(now)
        if len(_attempts) > 10000:
            expired = [key for key, values in _attempts.items() if not values or now - values[-1] >= _WINDOW_SECONDS]
            for key in expired:
                _attempts.pop(key, None)
        return True, 0


def reset_for_tests() -> None:
    with _lock:
        _attempts.clear()
