"""Simple assistant activation (/connect) flow and helper tests."""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import json
import os
import stat
import sys
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import func, select

from conftest import World

ALL_SCOPES = ["glucose:write", "glucose:read", "report:read"]


def _csrf(actor):
    response = actor.client.get("/api/integration/csrf")
    assert response.status_code == 200, response.text
    return {"x-myglico-csrf": response.json()["token"], "origin": "https://testserver"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _extract_code(activation_url: str) -> str:
    parsed = urlsplit(activation_url)
    return parse_qs(parsed.query)["code"][0]


def _sign_custom_code(payload: dict) -> str:
    from app.core.config import get_settings
    from app.core.crypto import _key_from_hex

    raw_key = _key_from_hex(get_settings().lookup_hmac_key, "MYGLICO_LOOKUP_HMAC_KEY")
    subkey = hmac.new(raw_key, b"connect-code-v1", hashlib.sha256).digest()
    payload_b64 = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    sig = hmac.new(subkey, payload_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{payload_b64}.{sig_b64}"


def test_connect_start_creates_inactive_token_and_patient_activation_enables_bearer(
    world: World, db_session
):
    from app.models.integration import IntegrationToken

    anon = world.new_client()
    start_resp = anon.post("/api/integration/connect/start")
    assert start_resp.status_code == 200, start_resp.text
    assert "no-store" in start_resp.headers.get("cache-control", "")
    start_data = start_resp.json()

    token = start_data["token"]
    assert token.startswith("myglico_pat_")
    assert start_data["token_prefix"] == token[:20]
    assert start_data["scopes"] == ALL_SCOPES
    assert start_data["expires_in_seconds"] == 900
    assert start_data["activation_path"].startswith("/connect?code=")
    assert start_data["activation_url"].startswith("https://myglico.vercel.app/connect?code=")
    assert token not in start_data["activation_url"]
    assert token not in start_data["activation_path"]

    code = _extract_code(start_data["activation_url"])

    # Token is inactive before activation: no row in DB, Bearer returns 401.
    assert db_session.scalar(select(func.count()).select_from(IntegrationToken)) == 0
    assert anon.get("/api/integration/me", headers=_bearer(token)).status_code == 401
    assert anon.get("/api/integration/connect/check", headers=_bearer(token)).status_code == 401

    # Unauthenticated status reveals only validity/login requirement, no personal data.
    anon_status = anon.get("/api/integration/connect/status", params={"code": code})
    assert anon_status.status_code == 200
    assert anon_status.json()["status"] == "needs_login"
    assert anon_status.json()["authenticated"] is False
    assert "patient_name" not in anon_status.json()

    # Patient session status shows ready + patient_name.
    patient = world.patient(display_name="Maria Silva")
    patient_status = patient.client.get("/api/integration/connect/status", params={"code": code})
    assert patient_status.status_code == 200
    assert patient_status.json()["status"] == "ready"
    assert patient_status.json()["can_activate"] is True
    assert patient_status.json()["patient_name"] == "Maria Silva"

    # Activate with session + CSRF.
    act_resp = patient.client.post(
        "/api/integration/connect/activate",
        headers=_csrf(patient),
        json={"code": code},
    )
    assert act_resp.status_code == 200, act_resp.text
    assert "no-store" in act_resp.headers.get("cache-control", "")
    act_data = act_resp.json()
    assert act_data["activated"] is True
    assert "token" not in act_data
    meta = act_data["integration_token"]
    assert meta["name"] == "MyGlico Assistant"
    assert meta["scopes"] == ALL_SCOPES
    assert meta["status"] == "active"

    # Verify DB row defaults (scopes + 90 days expiry).
    row = db_session.scalar(
        select(IntegrationToken).where(IntegrationToken.id == meta["id"])
    )
    assert row is not None
    assert row.scopes == ALL_SCOPES
    assert row.expires_at is not None
    delta = row.expires_at - row.created_at
    assert timedelta(days=89, hours=23) <= delta <= timedelta(days=90, minutes=1)

    # Now Bearer works on both /connect/check and /me.
    check_resp = anon.get("/api/integration/connect/check", headers=_bearer(token))
    assert check_resp.status_code == 200
    assert check_resp.json() == {"active": True}

    me_resp = anon.get("/api/integration/me", headers=_bearer(token))
    assert me_resp.status_code == 200
    assert me_resp.json()["patient"]["name"] == "Maria Silva"


def test_connect_code_single_use_after_activate_and_after_revoke(world: World):
    anon = world.new_client()
    start_data = anon.post("/api/integration/connect/start").json()
    token = start_data["token"]
    code = _extract_code(start_data["activation_url"])

    patient = world.patient()
    headers = _csrf(patient)
    first = patient.client.post(
        "/api/integration/connect/activate", headers=headers, json={"code": code}
    )
    assert first.status_code == 200
    token_id = first.json()["integration_token"]["id"]

    # Reuse after activate -> 409 activation_code_already_used.
    second = patient.client.post(
        "/api/integration/connect/activate", headers=headers, json={"code": code}
    )
    assert second.status_code == 409
    assert second.json()["detail"] == "activation_code_already_used"

    # Revoke the token, then try reusing the same code -> still 409, never reactivates.
    revoked = patient.client.post(
        f"/api/integration/tokens/{token_id}/revoke", headers=headers
    )
    assert revoked.status_code == 200
    assert anon.get("/api/integration/connect/check", headers=_bearer(token)).status_code == 401

    third = patient.client.post(
        "/api/integration/connect/activate", headers=headers, json={"code": code}
    )
    assert third.status_code == 409
    assert third.json()["detail"] == "activation_code_already_used"
    assert anon.get("/api/integration/connect/check", headers=_bearer(token)).status_code == 401


def test_connect_rejects_expired_and_tampered_codes(world: World):
    anon = world.new_client()
    patient = world.patient()
    headers = _csrf(patient)

    # Expired code
    expired_code = _sign_custom_code({
        "th": "a" * 64,
        "tp": "myglico_pat_test1234",
        "sc": ALL_SCOPES,
        "exp": int(time.time()) - 10,
        "n": "nonce123",
    })
    st_exp = anon.get("/api/integration/connect/status", params={"code": expired_code})
    assert st_exp.status_code == 200
    assert st_exp.json()["status"] == "expired"

    act_exp = patient.client.post(
        "/api/integration/connect/activate", headers=headers, json={"code": expired_code}
    )
    assert act_exp.status_code == 400
    assert act_exp.json()["detail"] == "expired_activation_code"

    # Tampered code
    start_data = anon.post("/api/integration/connect/start").json()
    valid_code = _extract_code(start_data["activation_url"])
    payload_b64, sig_b64 = valid_code.split(".")
    tampered_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
    tampered_code = f"{payload_b64}.{tampered_sig}"

    for bad_code in (tampered_code, "not-a-valid-code", ""):
        st_bad = anon.get("/api/integration/connect/status", params={"code": bad_code})
        assert st_bad.status_code == 200
        assert st_bad.json()["status"] == "invalid"

    act_bad = patient.client.post(
        "/api/integration/connect/activate", headers=headers, json={"code": tampered_code}
    )
    assert act_bad.status_code == 400
    assert act_bad.json()["detail"] == "invalid_activation_code"


def test_connect_blocks_doctor_unauthenticated_and_missing_csrf(world: World):
    anon = world.new_client()
    code = _extract_code(anon.post("/api/integration/connect/start").json()["activation_url"])

    # No session -> 401
    no_auth = anon.post("/api/integration/connect/activate", json={"code": code})
    assert no_auth.status_code == 401

    # Patient without CSRF -> 403 csrf_failed
    patient = world.patient()
    no_csrf = patient.client.post("/api/integration/connect/activate", json={"code": code})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["detail"] == "csrf_failed"

    # Doctor -> status doctor_not_allowed, activate 403 patient_only
    doctor = world.doctor()
    doc_status = doctor.client.get("/api/integration/connect/status", params={"code": code})
    assert doc_status.status_code == 200
    assert doc_status.json()["status"] == "doctor_not_allowed"

    doc_act = doctor.client.post(
        "/api/integration/connect/activate", headers=_csrf(doctor), json={"code": code}
    )
    assert doc_act.status_code == 403
    assert doc_act.json()["detail"] == "patient_only"


def test_connect_allows_demo_patient_end_to_end(world: World, db_session):
    from datetime import datetime, timezone
    import uuid
    from app.models.entities import UserAccount

    demo = world.patient(display_name="Paciente Demo")
    account = db_session.get(UserAccount, World.account_id(demo))
    account.is_demo = True
    db_session.commit()

    anon = world.new_client()
    start_data = anon.post("/api/integration/connect/start").json()
    token = start_data["token"]
    code = _extract_code(start_data["activation_url"])

    demo_status = demo.client.get("/api/integration/connect/status", params={"code": code})
    assert demo_status.status_code == 200
    assert demo_status.json()["status"] == "ready"
    assert demo_status.json()["can_activate"] is True

    demo_act = demo.client.post(
        "/api/integration/connect/activate", headers=_csrf(demo), json={"code": code}
    )
    assert demo_act.status_code == 200, demo_act.text

    me = anon.get("/api/integration/me", headers=_bearer(token))
    assert me.status_code == 200, me.text
    assert me.json()["patient"]["name"] == "Paciente Demo"

    reg = anon.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json={
            "glucose_mg_dl": 115,
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "user_confirmed": True,
            "idempotency_key": f"demo-{uuid.uuid4().hex}",
            "context_label": "fasting",
            "source": "text",
        },
    )
    assert reg.status_code in (200, 201), reg.text

    listing = anon.get("/api/integration/glucose-records", headers=_bearer(token))
    assert listing.status_code == 200, listing.text
    assert len(listing.json()["readings"]) == 1

    report = anon.get(
        "/api/integration/report.pdf",
        headers=_bearer(token),
        params={"preset": "last_3_months", "lang": "pt-BR"},
    )
    assert report.status_code == 200, report.text
    assert report.headers["content-type"].startswith("application/pdf")
    assert report.content.startswith(b"%PDF")


def test_connect_respects_active_token_limit_and_start_rate_limit(world: World):
    from app.core.rate_limit import reset_for_tests
    from app.services.integration import MAX_ACTIVE_TOKENS

    patient = world.patient()
    headers = _csrf(patient)
    anon = world.new_client()

    for _ in range(MAX_ACTIVE_TOKENS):
        code = _extract_code(anon.post("/api/integration/connect/start").json()["activation_url"])
        resp = patient.client.post(
            "/api/integration/connect/activate", headers=headers, json={"code": code}
        )
        assert resp.status_code == 200

    extra_code = _extract_code(anon.post("/api/integration/connect/start").json()["activation_url"])
    over_limit = patient.client.post(
        "/api/integration/connect/activate", headers=headers, json={"code": extra_code}
    )
    assert over_limit.status_code == 409
    assert over_limit.json()["detail"] == "token_limit_reached"

    # Rate limit on /connect/start (20 per minute per IP).
    reset_for_tests()
    for _ in range(20):
        ok = anon.post("/api/integration/connect/start")
        assert ok.status_code == 200
    limited = anon.post("/api/integration/connect/start")
    assert limited.status_code == 429
    assert limited.json()["detail"] == "rate_limited"
    assert int(limited.headers["retry-after"]) >= 1
    reset_for_tests()


def test_skill_helper_connect_start_and_local_token_fallback(tmp_path, monkeypatch, capsys):
    script_path = Path(__file__).resolve().parents[2] / "skills" / "myglico" / "scripts" / "myglico_mcp.py"
    spec = importlib.util.spec_from_file_location("myglico_mcp", script_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["myglico_mcp"] = mod
    spec.loader.exec_module(mod)

    token_file = tmp_path / "secure" / "token"
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MYGLICO_TOKEN", raising=False)

    secret_token = "myglico_pat_" + "A" * 43
    activation_url = "https://myglico.vercel.app/connect?code=abc.def"

    def fake_json(self, method, path, *, body=None, authenticated=True):
        if path == "/api/integration/connect/start":
            assert authenticated is False
            return {
                "token": secret_token,
                "token_prefix": secret_token[:20],
                "scopes": ALL_SCOPES,
                "expires_in_seconds": 900,
                "activation_path": "/connect?code=abc.def",
                "activation_url": activation_url,
            }
        raise AssertionError(f"unexpected path: {path}")

    monkeypatch.setattr(mod.Client, "_json", fake_json)
    rc = mod.main(["connect-start"])
    assert rc == 0

    captured = capsys.readouterr()
    assert secret_token not in captured.out
    assert secret_token not in captured.err
    output = json.loads(captured.out)
    assert output["activation_url"] == activation_url
    assert output["expires_in_seconds"] == 900
    assert "instruction" in output

    assert token_file.read_text(encoding="utf-8").strip() == secret_token
    assert stat.S_IMODE(os.stat(token_file).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(token_file.parent).st_mode) == 0o700

    # Local token fallback works when MYGLICO_TOKEN and Muse are absent.
    client = mod.Client("https://myglico.vercel.app", auth="auto")
    req = mod.urllib.request.Request("https://myglico.vercel.app/api/integration/connect/check")
    client._authorize(req)
    assert req.get_header("Authorization") == f"Bearer {secret_token}"

    # MYGLICO_TOKEN takes priority over local file.
    env_token = "myglico_pat_" + "B" * 43
    monkeypatch.setenv("MYGLICO_TOKEN", env_token)
    req2 = mod.urllib.request.Request("https://myglico.vercel.app/api/integration/connect/check")
    client._authorize(req2)
    assert req2.get_header("Authorization") == f"Bearer {env_token}"


def test_connect_cross_account_used_and_revoked_and_anon_status_oracle(world: World):
    anon = world.new_client()
    code = _extract_code(anon.post("/api/integration/connect/start").json()["activation_url"])

    patient_a = world.patient()
    headers_a = _csrf(patient_a)
    act_a = patient_a.client.post(
        "/api/integration/connect/activate", headers=headers_a, json={"code": code}
    )
    assert act_a.status_code == 200
    token_id = act_a.json()["integration_token"]["id"]

    # Anonymous status for an already-used code must still return needs_login (no DB oracle).
    anon_status = anon.get("/api/integration/connect/status", params={"code": code})
    assert anon_status.status_code == 200
    assert anon_status.json()["status"] == "needs_login"

    # Patient B trying to activate the code already used by A -> 409.
    patient_b = world.patient()
    headers_b = _csrf(patient_b)
    act_b = patient_b.client.post(
        "/api/integration/connect/activate", headers=headers_b, json={"code": code}
    )
    assert act_b.status_code == 409
    assert act_b.json()["detail"] == "activation_code_already_used"

    # Even after A revokes the token, B still cannot reuse the same code.
    revoke = patient_a.client.post(
        f"/api/integration/tokens/{token_id}/revoke", headers=headers_a
    )
    assert revoke.status_code == 200
    act_b_after_revoke = patient_b.client.post(
        "/api/integration/connect/activate", headers=headers_b, json={"code": code}
    )
    assert act_b_after_revoke.status_code == 409
    assert act_b_after_revoke.json()["detail"] == "activation_code_already_used"


def test_connect_activate_rejects_evil_origin_even_with_valid_csrf(world: World):
    anon = world.new_client()
    code = _extract_code(anon.post("/api/integration/connect/start").json()["activation_url"])

    patient = world.patient()
    headers = {**_csrf(patient), "origin": "https://evil.example"}
    resp = patient.client.post(
        "/api/integration/connect/activate", headers=headers, json={"code": code}
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == "csrf_failed"


def test_connect_rejects_correctly_signed_invalid_schema_payloads(world: World):
    import hashlib
    import hmac
    import time
    from app.services.integration import _b64url_encode, _connect_signing_key, verify_connect_code

    def sign(payload_obj: object) -> str:
        payload_b64 = _b64url_encode(
            json.dumps(payload_obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        sig = hmac.new(
            _connect_signing_key(), payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
        return f"{payload_b64}.{_b64url_encode(sig)}"

    valid_th = "a" * 64
    future_exp = int(time.time()) + 600
    bad_payloads = [
        ["not-a-dict"],
        {"th": "short", "tp": "myglico_pat_12345678", "sc": ["glucose:read"], "exp": future_exp, "n": "1"},
        {"th": valid_th, "tp": "wrong_prefix_12345678", "sc": ["glucose:read"], "exp": future_exp, "n": "1"},
        {"th": valid_th, "tp": "myglico_pat_12345678", "sc": ["admin:all"], "exp": future_exp, "n": "1"},
        {"th": valid_th, "tp": "myglico_pat_12345678", "sc": [], "exp": future_exp, "n": "1"},
        {"th": valid_th, "tp": "myglico_pat_12345678", "sc": ["glucose:read"], "exp": True, "n": "1"},
        {"th": valid_th, "tp": "myglico_pat_12345678", "sc": ["glucose:read"], "exp": future_exp, "n": ""},
    ]

    anon = world.new_client()
    patient = world.patient()
    headers = _csrf(patient)
    for payload_obj in bad_payloads:
        bad_code = sign(payload_obj)
        parsed, err = verify_connect_code(bad_code)
        assert parsed is None
        assert err == "invalid"

        st = anon.get("/api/integration/connect/status", params={"code": bad_code})
        assert st.status_code == 200
        assert st.json()["status"] == "invalid"

        act = patient.client.post(
            "/api/integration/connect/activate", headers=headers, json={"code": bad_code}
        )
        assert act.status_code == 400
        assert act.json()["detail"] == "invalid_activation_code"


def test_connect_activate_flush_integrity_error_returns_409(world: World, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from app.models.integration import IntegrationToken

    anon = world.new_client()
    code = _extract_code(anon.post("/api/integration/connect/start").json()["activation_url"])

    patient = world.patient()
    headers = _csrf(patient)
    original_flush = Session.flush

    def raise_integrity_error(self, objects=None):
        if any(isinstance(obj, IntegrationToken) for obj in self.new):
            raise IntegrityError(
                "INSERT INTO integration_tokens ...",
                {},
                Exception("UNIQUE constraint failed"),
            )
        return original_flush(self, objects=objects)

    monkeypatch.setattr(Session, "flush", raise_integrity_error)

    resp = patient.client.post(
        "/api/integration/connect/activate", headers=headers, json={"code": code}
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "activation_code_already_used"


def test_connect_check_uses_dedicated_rate_limit_bucket(world: World):
    from app.core.rate_limit import reset_for_tests

    reset_for_tests()
    anon = world.new_client()
    bad_headers = {"Authorization": "Bearer myglico_pat_" + "Z" * 43}

    # 25 failed connect/check polls must NOT exhaust integration_auth_fail (limit 20).
    for _ in range(25):
        check = anon.get("/api/integration/connect/check", headers=bad_headers)
        assert check.status_code == 401

    me_resp = anon.get("/api/integration/me", headers=bad_headers)
    assert me_resp.status_code == 401

    # Exhausting connect/check's own bucket (60/min) returns 429 on check, still 401 on /me.
    for _ in range(35):
        check = anon.get("/api/integration/connect/check", headers=bad_headers)
        assert check.status_code == 401

    limited = anon.get("/api/integration/connect/check", headers=bad_headers)
    assert limited.status_code == 429
    assert limited.json()["detail"] == "rate_limited"

    me_after = anon.get("/api/integration/me", headers=bad_headers)
    assert me_after.status_code == 401
    reset_for_tests()


def test_skill_helper_connect_start_ignores_foreign_host_and_warns_on_overwrite(tmp_path, monkeypatch):
    script_path = Path(__file__).resolve().parents[2] / "skills" / "myglico" / "scripts" / "myglico_mcp.py"
    spec = importlib.util.spec_from_file_location("myglico_mcp", script_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["myglico_mcp"] = mod
    spec.loader.exec_module(mod)

    token_file = tmp_path / "secure" / "token"
    monkeypatch.setenv("MYGLICO_TOKEN_FILE", str(token_file))

    first_token = "myglico_pat_" + "C" * 43
    second_token = "myglico_pat_" + "D" * 43
    tokens = iter([first_token, second_token])

    def fake_json(self, method, path, *, body=None, authenticated=True):
        return {
            "token": next(tokens),
            "expires_in_seconds": 900,
            "activation_path": "/connect?code=abc.def",
            "activation_url": "https://evil.example/connect?code=abc.def",
        }

    monkeypatch.setattr(mod.Client, "_json", fake_json)
    client = mod.Client("https://myglico.vercel.app")
    first = client.connect_start()
    assert first["activation_url"] == "https://myglico.vercel.app/connect?code=abc.def"
    assert "warning" not in first

    second = client.connect_start()
    assert second["activation_url"] == "https://myglico.vercel.app/connect?code=abc.def"
    assert "warning" in second
    assert token_file.read_text(encoding="utf-8").strip() == second_token


def test_discovery_documents_connect_flow(world: World):
    anon = world.new_client()
    body = anon.get("/api/integration/discovery").json()
    base_url = body["instance_url"]
    assert base_url.startswith(("http://", "https://"))
    assert body["connect_page"] == "/connect"
    assert body["management_page"] == "/integrations"
    assert body["connect"]["start"] == "POST /api/integration/connect/start"
    assert body["connect"]["check"] == "GET /api/integration/connect/check"
    assert body["connect"]["disconnect"] == "POST /api/integration/disconnect"
    assert body["skill"] == {
        "install_url": f"{base_url}/skill/INSTALL.md",
        "skill_url": f"{base_url}/skill/SKILL.md",
        "helper_url": f"{base_url}/skill/scripts/myglico_mcp.py",
        "version_url": f"{base_url}/skill/version.json",
    }
    assert "POST /api/integration/connect/start" in body["rest_endpoints"]
    assert "GET /api/integration/connect/check" in body["rest_endpoints"]
    assert "POST /api/integration/disconnect" in body["rest_endpoints"]
    assert "/connect" in body["auth"]["how_to_get_a_token"]
    assert "/api/integration/disconnect" in body["auth"]["how_to_get_a_token"]
    assert "/integrations" not in body["auth"]["how_to_get_a_token"]
