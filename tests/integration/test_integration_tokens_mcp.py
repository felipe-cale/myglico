"""Integration tokens, Bearer REST API and the remote MCP endpoint."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from conftest import World

ALL_SCOPES = ["glucose:write", "glucose:read", "report:read"]


def _csrf(actor):
    response = actor.client.get("/api/integration/csrf")
    assert response.status_code == 200, response.text
    return {"x-myglico-csrf": response.json()["token"], "origin": "https://testserver"}


def _create_token(actor, scopes=ALL_SCOPES, name="Muse", **extra):
    response = actor.client.post(
        "/api/integration/tokens",
        headers=_csrf(actor),
        json={"name": name, "scopes": scopes, "current_password": actor.password, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _today_sp():
    return datetime.now(ZoneInfo("America/Sao_Paulo")).date()


def _register_payload(**overrides):
    payload = {
        "glucose_mg_dl": 128,
        "measured_at": _now_iso(),
        "user_confirmed": True,
        "idempotency_key": f"reading-{uuid.uuid4().hex}",
        "context_label": "pre_lunch",
        "source": "photo",
    }
    payload.update(overrides)
    return payload


def test_discovery_is_public_and_token_lifecycle_hides_secrets(world: World, db_session):
    from app.models.integration import IntegrationToken

    anonymous = world.new_client()
    discovery = anonymous.get("/api/integration/discovery")
    assert discovery.status_code == 200, discovery.text
    body = discovery.json()
    assert body["public_instance_url"] == "https://myglico.vercel.app"
    assert body["token_page"] == "/integrations"
    assert body["mcp_endpoint"] == "/api/mcp"
    assert {scope["name"] for scope in body["scopes"]} == set(ALL_SCOPES)
    assert "myglico_register_glucose" in body["tools"]

    patient = world.patient()
    # Creating without CSRF is refused before anything is stored.
    refused = patient.client.post(
        "/api/integration/tokens",
        json={"name": "x", "scopes": ALL_SCOPES, "current_password": patient.password},
    )
    assert refused.status_code == 403

    created = _create_token(patient)
    plaintext = created["token"]
    assert plaintext.startswith("myglico_pat_")
    metadata = created["integration_token"]
    assert metadata["token_prefix"] == plaintext[:20]
    assert metadata["scopes"] == ALL_SCOPES
    assert metadata["status"] == "active"
    assert metadata["expires_at"] is not None  # 90-day default
    assert "token_hash" not in metadata

    row = db_session.scalar(select(IntegrationToken).where(IntegrationToken.id == metadata["id"]))
    assert row is not None
    from app.services.integration import token_hash

    assert row.token_hash == token_hash(plaintext)
    assert row.token_hash != hashlib.sha256(plaintext.encode()).hexdigest()
    assert row.token_hash != plaintext
    assert plaintext not in (row.token_prefix, row.name)

    listing = patient.client.get("/api/integration/tokens")
    assert listing.status_code == 200, listing.text
    assert listing.headers["cache-control"] == "no-store, private"
    listed = listing.json()["tokens"]
    assert [item["id"] for item in listed] == [metadata["id"]]
    assert plaintext not in listing.text
    assert row.token_hash not in listing.text

    me = anonymous.get("/api/integration/me", headers=_bearer(plaintext))
    assert me.status_code == 200, me.text
    assert me.json()["patient"]["id"] == patient.id
    assert me.json()["patient"]["timezone"] == "America/Sao_Paulo"
    assert me.json()["capabilities"]["register_glucose"] is True
    assert "email" not in me.text


def test_register_requires_confirmation_and_is_idempotent(world: World, db_session):
    from app.models.entities import GlucoseRecord, GlucoseRecordSource, ProvenanceEvent

    patient = world.patient()
    token = _create_token(patient)["token"]
    anonymous = world.new_client()

    unconfirmed = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json=_register_payload(user_confirmed=False),
    )
    assert unconfirmed.status_code == 422, unconfirmed.text
    assert unconfirmed.json()["detail"] == "user_confirmation_required"
    assert db_session.scalar(
        select(func.count()).select_from(GlucoseRecord)
        .where(GlucoseRecord.patient_id == patient.id)
    ) == 0

    out_of_range = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json=_register_payload(glucose_mg_dl=601),
    )
    assert out_of_range.status_code == 422

    payload = _register_payload()
    created = anonymous.post(
        "/api/integration/glucose-records", headers=_bearer(token), json=payload
    )
    assert created.status_code == 201, created.text
    record = created.json()["glucose_record"]
    assert created.json()["duplicate"] is False
    assert record["glucose_mg_dl"] == 128
    assert record["context_label"] == "pre_lunch"
    assert record["source_type"] == "integration_photo"

    source = db_session.scalar(
        select(GlucoseRecordSource)
        .where(GlucoseRecordSource.glucose_record_id == record["id"])
    )
    assert source is not None and source.source_type == "integration_photo"
    assert source.metadata_json["integration_token_id"]
    event = db_session.scalar(
        select(ProvenanceEvent).where(ProvenanceEvent.entity_id == record["id"])
    )
    assert event is not None
    assert event.activity_type == "integration_glucose_entry"
    assert event.source_type == "integration_photo"

    replay = anonymous.post(
        "/api/integration/glucose-records", headers=_bearer(token), json=payload
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["glucose_record"]["id"] == record["id"]

    conflict = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json={**payload, "glucose_mg_dl": 129},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == "idempotency_key_conflict"

    listing = anonymous.get("/api/integration/glucose-records", headers=_bearer(token))
    assert listing.status_code == 200, listing.text
    assert listing.json()["count"] == 1
    assert listing.json()["readings"][0]["id"] == record["id"]

    summary = anonymous.get(
        "/api/integration/glucose-summary",
        headers=_bearer(token),
        params={"preset": "last_3_months"},
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["count"] == 1
    assert summary.json()["avg_glucose_mg_dl"] == 128.0
    assert summary.json()["period"]["end_date"] == _today_sp().isoformat()


def test_report_pdf_preset_and_period_and_read_only_scope(world: World):
    patient = world.patient()
    full = _create_token(patient)["token"]
    anonymous = world.new_client()
    created = anonymous.post(
        "/api/integration/glucose-records", headers=_bearer(full), json=_register_payload()
    )
    assert created.status_code == 201, created.text

    preset = anonymous.get(
        "/api/integration/report.pdf",
        headers=_bearer(full),
        params={"preset": "last_3_months", "lang": "pt-BR"},
    )
    assert preset.status_code == 200, preset.text
    assert preset.headers["content-type"].startswith("application/pdf")
    assert preset.content.startswith(b"%PDF")
    assert "attachment" in preset.headers["content-disposition"]
    assert preset.headers["x-myglico-report-requested-end"] == _today_sp().isoformat()
    assert preset.headers["x-myglico-report-end"] == _today_sp().isoformat()
    assert preset.headers["cache-control"] == "no-store, private"

    today = _today_sp()
    explicit = anonymous.get(
        "/api/integration/report.pdf",
        headers=_bearer(full),
        params={
            "start_date": (today - timedelta(days=7)).isoformat(),
            "end_date": today.isoformat(),
            "lang": "en-US",
        },
    )
    assert explicit.status_code == 200, explicit.text
    assert explicit.content.startswith(b"%PDF")

    read_only = _create_token(patient, scopes=["glucose:read"], name="Reader")["token"]
    summary = anonymous.get("/api/integration/glucose-summary", headers=_bearer(read_only))
    assert summary.status_code == 200, summary.text

    write = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(read_only),
        json=_register_payload(),
    )
    assert write.status_code == 403
    assert write.json()["detail"] == "insufficient_scope"

    report = anonymous.get(
        "/api/integration/report.pdf",
        headers=_bearer(read_only),
        params={"preset": "last_3_months"},
    )
    assert report.status_code == 403


def test_revocation_expiry_doctor_and_patient_isolation(world: World, db_session):
    from app.models.integration import IntegrationToken

    patient_a = world.patient()
    patient_b = world.patient()
    token_a = _create_token(patient_a)
    token_b = _create_token(patient_b)["token"]
    anonymous = world.new_client()

    created_b = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token_b),
        json=_register_payload(glucose_mg_dl=140),
    )
    assert created_b.status_code == 201, created_b.text

    # Patient A's token only ever sees patient A's (empty) log.
    listing_a = anonymous.get(
        "/api/integration/glucose-records", headers=_bearer(token_a["token"])
    )
    assert listing_a.status_code == 200, listing_a.text
    assert listing_a.json()["count"] == 0
    me_a = anonymous.get("/api/integration/me", headers=_bearer(token_a["token"]))
    assert me_a.json()["patient"]["id"] == patient_a.id

    # A doctor cannot create patient integration tokens.
    doctor = world.doctor()
    doctor_create = doctor.client.post(
        "/api/integration/tokens",
        headers=_csrf(doctor),
        json={"name": "Doctor token", "scopes": ALL_SCOPES,
              "current_password": doctor.password},
    )
    assert doctor_create.status_code == 403

    # Invalid and revoked tokens are 401.
    invalid = anonymous.get("/api/integration/me", headers=_bearer("myglico_pat_nope"))
    assert invalid.status_code == 401
    assert anonymous.get("/api/integration/me").status_code == 401

    token_id = token_a["integration_token"]["id"]
    revoked = patient_a.client.post(
        f"/api/integration/tokens/{token_id}/revoke", headers=_csrf(patient_a)
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["integration_token"]["status"] == "revoked"
    after = anonymous.get("/api/integration/me", headers=_bearer(token_a["token"]))
    assert after.status_code == 401

    # Expired tokens are 401 too.
    expiring = _create_token(patient_a, name="Expiring")
    row = db_session.get(IntegrationToken, expiring["integration_token"]["id"])
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db_session.commit()
    expired = anonymous.get("/api/integration/me", headers=_bearer(expiring["token"]))
    assert expired.status_code == 401


def test_active_token_limit_and_expiry_choices(world: World):
    patient = world.patient()
    bad_expiry = patient.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient),
        json={"name": "Bad", "scopes": ALL_SCOPES, "expires_in_days": 7,
              "current_password": patient.password},
    )
    assert bad_expiry.status_code == 422

    never = _create_token(patient, name="Never expires", expires_in_days=None)
    assert never["integration_token"]["expires_at"] is None
    for index in range(9):
        _create_token(patient, name=f"Token {index}")
    over_limit = patient.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient),
        json={"name": "One too many", "scopes": ALL_SCOPES,
              "current_password": patient.password},
    )
    assert over_limit.status_code == 409
    assert over_limit.json()["detail"] == "token_limit_reached"


def _mcp(client, token, method, params=None, request_id=1):
    headers = _bearer(token) if token else {}
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if request_id is not None:
        body["id"] = request_id
    return client.post("/api/mcp", headers=headers, json=body)


def test_mcp_protocol_tools_and_errors(world: World):
    patient = world.patient()
    token = _create_token(patient)["token"]
    anonymous = world.new_client()

    assert _mcp(anonymous, None, "initialize").status_code == 401
    assert anonymous.get("/api/mcp").status_code == 405

    initialize = _mcp(
        anonymous, token, "initialize",
        {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test"}},
    )
    assert initialize.status_code == 200, initialize.text
    result = initialize.json()["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert result["serverInfo"]["name"] == "myglico"
    assert result["capabilities"]["tools"]["listChanged"] is False

    notification = _mcp(anonymous, token, "notifications/initialized", request_id=None)
    assert notification.status_code == 202
    assert notification.content == b""

    ping = _mcp(anonymous, token, "ping", request_id=2)
    assert ping.json()["result"] == {}

    tools = _mcp(anonymous, token, "tools/list", request_id=3).json()["result"]["tools"]
    by_name = {tool["name"]: tool for tool in tools}
    assert set(by_name) == {
        "myglico_me",
        "myglico_register_glucose",
        "myglico_list_glucose_readings",
        "myglico_glucose_summary",
        "myglico_report_pdf",
    }
    assert by_name["myglico_me"]["annotations"]["readOnlyHint"] is True
    assert by_name["myglico_register_glucose"]["annotations"]["readOnlyHint"] is False
    assert "user_confirmed" in by_name["myglico_register_glucose"]["inputSchema"]["required"]

    unconfirmed = _mcp(
        anonymous, token, "tools/call",
        {"name": "myglico_register_glucose", "arguments": {
            "glucose_mg_dl": 110, "measured_at": _now_iso(),
            "user_confirmed": False, "idempotency_key": f"mcp-{uuid.uuid4().hex}",
        }},
        request_id=4,
    )
    assert unconfirmed.json()["result"]["isError"] is True
    assert "user_confirmation_required" in unconfirmed.json()["result"]["content"][0]["text"]

    registered = _mcp(
        anonymous, token, "tools/call",
        {"name": "myglico_register_glucose", "arguments": {
            "glucose_mg_dl": 110, "measured_at": _now_iso(),
            "user_confirmed": True, "idempotency_key": f"mcp-{uuid.uuid4().hex}",
            "context_label": "pre_breakfast", "source": "audio",
        }},
        request_id=5,
    )
    assert registered.status_code == 200, registered.text
    structured = registered.json()["result"]["structuredContent"]
    assert registered.json()["result"]["isError"] is False
    assert structured["glucose_record"]["glucose_mg_dl"] == 110
    assert structured["glucose_record"]["source_type"] == "integration_audio"

    report = _mcp(
        anonymous, token, "tools/call",
        {"name": "myglico_report_pdf", "arguments": {"preset": "last_3_months", "lang": "pt-BR"}},
        request_id=6,
    )
    report_result = report.json()["result"]
    assert report_result["isError"] is False
    info = report_result["structuredContent"]
    assert info["download_path"].startswith("/api/integration/report.pdf?")
    assert "preset=last_3_months" in info["download_path"]
    assert info["filename"].startswith("myglico-report-")
    assert info["filename"].endswith(".pdf")
    assert info["report_period"]["end_date"] == _today_sp().isoformat()
    assert info["period"]["end_date"] == _today_sp().isoformat()
    assert "%PDF" not in report.text

    # The advertised download path really serves the PDF with the same token.
    download = anonymous.get(info["download_path"], headers=_bearer(token))
    assert download.status_code == 200, download.text
    assert download.content.startswith(b"%PDF")

    unknown_tool = _mcp(
        anonymous, token, "tools/call", {"name": "nope", "arguments": {}}, request_id=7
    )
    assert unknown_tool.json()["error"]["code"] == -32602

    unknown_method = _mcp(anonymous, token, "resources/list", request_id=8)
    assert unknown_method.json()["error"]["code"] == -32601


def test_token_creation_step_up_csrf_origin_demo_and_double_submit(world: World, db_session):
    from app.models.entities import UserAccount

    patient = world.patient()

    wrong_password = patient.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient),
        json={"name": "x", "scopes": ALL_SCOPES, "current_password": "not-the-password"},
    )
    assert wrong_password.status_code == 403
    assert wrong_password.json()["detail"] == "invalid_current_password"

    evil_origin = patient.client.post(
        "/api/integration/tokens",
        headers={**_csrf(patient), "origin": "https://evil.example"},
        json={"name": "x", "scopes": ALL_SCOPES, "current_password": patient.password},
    )
    assert evil_origin.status_code == 403
    assert evil_origin.json()["detail"] == "csrf_failed"

    request_id = str(uuid.uuid4())
    created = _create_token(patient, client_request_id=request_id)
    assert created["token"].startswith("myglico_pat_")
    replay = patient.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient),
        json={"name": "Muse", "scopes": ALL_SCOPES,
              "current_password": patient.password, "client_request_id": request_id},
    )
    assert replay.status_code == 409
    assert replay.json()["detail"] == "token_already_created"
    listing = patient.client.get("/api/integration/tokens").json()["tokens"]
    assert len(listing) == 1  # double-submit minted exactly one token

    demo = world.patient()
    account = db_session.get(UserAccount, World.account_id(demo))
    account.is_demo = True
    db_session.commit()
    demo_create = demo.client.post(
        "/api/integration/tokens",
        headers=_csrf(demo),
        json={"name": "demo", "scopes": ALL_SCOPES, "current_password": demo.password},
    )
    assert demo_create.status_code == 201, demo_create.text
    demo_token = demo_create.json()["token"]
    assert demo_token.startswith("myglico_pat_")
    demo_me = world.new_client().get("/api/integration/me", headers=_bearer(demo_token))
    assert demo_me.status_code == 200, demo_me.text

    doctor = world.doctor()
    doc_create = doctor.client.post(
        "/api/integration/tokens",
        headers=_csrf(doctor),
        json={"name": "doc", "scopes": ALL_SCOPES, "current_password": doctor.password},
    )
    assert doc_create.status_code == 403
    assert doc_create.json()["detail"] == "patient_only"


def test_bearer_only_via_header_and_payload_validation(world: World):
    patient = world.patient()
    token = _create_token(patient)["token"]
    anonymous = world.new_client()

    # Token in the query string must never authenticate.
    via_query = anonymous.get(f"/api/integration/me?token={token}")
    assert via_query.status_code == 401
    via_cookie = anonymous.get(
        "/api/integration/me", headers={"Cookie": f"myglico_session={token}"}
    )
    assert via_cookie.status_code == 401

    future = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json=_register_payload(
            measured_at=(datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        ),
    )
    assert future.status_code == 422
    assert future.json()["detail"] == "measured_at_in_future"

    string_value = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json=_register_payload(glucose_mg_dl="128"),
    )
    assert string_value.status_code == 422

    # Idempotency is scoped by patient: a rotated token replaying the same
    # confirmed reading still deduplicates.
    payload = _register_payload()
    first = anonymous.post(
        "/api/integration/glucose-records", headers=_bearer(token), json=payload
    )
    assert first.status_code == 201, first.text
    rotated = _create_token(patient, name="Rotated")["token"]
    replay = anonymous.post(
        "/api/integration/glucose-records", headers=_bearer(rotated), json=payload
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["glucose_record"]["id"] == first.json()["glucose_record"]["id"]


def test_report_without_readings_and_last_3_months_definition(world: World, db_session):
    from datetime import date as _date
    from types import SimpleNamespace

    from app.models.entities import Patient
    from app.services.integration import last_3_months_period

    # Calendar-month clamp: 31 May -> window starts 1 Mar.
    fake = SimpleNamespace(timezone="America/Sao_Paulo")
    assert last_3_months_period(fake, today=_date(2026, 5, 31)) == (
        _date(2026, 3, 1), _date(2026, 5, 31)
    )
    assert last_3_months_period(fake, today=_date(2026, 12, 12)) == (
        _date(2026, 9, 13), _date(2026, 12, 12)
    )
    assert last_3_months_period(fake, today=_date(2027, 1, 15)) == (
        _date(2026, 10, 16), _date(2027, 1, 15)
    )

    patient = world.patient()
    token = _create_token(patient)["token"]
    anonymous = world.new_client()

    empty = anonymous.get(
        "/api/integration/report.pdf",
        headers=_bearer(token),
        params={"preset": "last_3_months"},
    )
    assert empty.status_code == 422
    assert empty.json()["detail"] == "no_readings_in_period"

    # A period entirely before the only reading must not silently deliver a
    # PDF clamped to a different period.
    created = anonymous.post(
        "/api/integration/glucose-records", headers=_bearer(token), json=_register_payload()
    )
    assert created.status_code == 201, created.text
    today = _today_sp()
    before = anonymous.get(
        "/api/integration/report.pdf",
        headers=_bearer(token),
        params={
            "start_date": (today - timedelta(days=400)).isoformat(),
            "end_date": (today - timedelta(days=370)).isoformat(),
        },
    )
    assert before.status_code == 422
    assert before.json()["detail"] == "no_readings_in_period"

    # Summary period follows the patient timezone, not the server's.
    row = db_session.get(Patient, patient.id)
    row.timezone = "Pacific/Kiritimati"
    db_session.commit()
    summary = anonymous.get(
        "/api/integration/glucose-summary",
        headers=_bearer(token),
        params={"preset": "last_3_months"},
    )
    assert summary.status_code == 200, summary.text
    expected_end = datetime.now(ZoneInfo("Pacific/Kiritimati")).date()
    assert summary.json()["period"]["end_date"] == expected_end.isoformat()
    assert summary.json()["period"]["timezone"] == "Pacific/Kiritimati"


def test_report_pdf_clamps_to_available_data_and_reports_effective_period(world: World):
    patient = world.patient()
    token = _create_token(patient)["token"]
    anonymous = world.new_client()

    today = _today_sp()
    reading_day = today - timedelta(days=5)
    measured = datetime.combine(reading_day, datetime.min.time()).replace(hour=9, minute=30)
    created = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json=_register_payload(measured_at=measured.isoformat()),
    )
    assert created.status_code == 201, created.text

    req_start = (today - timedelta(days=20)).isoformat()
    req_end = today.isoformat()
    pdf_resp = anonymous.get(
        "/api/integration/report.pdf",
        headers=_bearer(token),
        params={"start_date": req_start, "end_date": req_end},
    )
    assert pdf_resp.status_code == 200, pdf_resp.text
    assert pdf_resp.headers["x-myglico-report-requested-start"] == req_start
    assert pdf_resp.headers["x-myglico-report-requested-end"] == req_end
    assert pdf_resp.headers["x-myglico-report-start"] == reading_day.isoformat()
    assert pdf_resp.headers["x-myglico-report-end"] == reading_day.isoformat()

    mcp_resp = _mcp(
        anonymous,
        token,
        "tools/call",
        {
            "name": "myglico_report_pdf",
            "arguments": {"start_date": req_start, "end_date": req_end, "lang": "pt-BR"},
        },
        request_id="req-clamp",
    )
    assert mcp_resp.status_code == 200
    info = mcp_resp.json()["result"]["structuredContent"]
    assert info["period"]["start_date"] == req_start
    assert info["period"]["end_date"] == req_end
    assert info["report_period"]["start_date"] == reading_day.isoformat()
    assert info["report_period"]["end_date"] == reading_day.isoformat()


def test_register_idempotency_atomicity_rollback_and_race_recovery(
    world: World, db_session, monkeypatch
):
    import pytest
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    from app.models.entities import GlucoseRecord
    from app.models.integration import IntegrationIdempotencyRecord

    patient = world.patient()
    token = _create_token(patient)["token"]
    anonymous = world.new_client()
    # Warm last_used_at so resolve_token does not commit during the test calls.
    assert anonymous.get("/api/integration/me", headers=_bearer(token)).status_code == 200

    # Failure mid-transaction must not leave an orphan glucose record or receipt.
    def fail_commit(self):
        raise RuntimeError("simulated_commit_failure")

    monkeypatch.setattr(Session, "commit", fail_commit)
    failed_resp = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json=_register_payload(),
    )
    monkeypatch.undo()
    assert failed_resp.status_code == 500
    assert db_session.scalar(
        select(func.count()).select_from(GlucoseRecord).where(GlucoseRecord.patient_id == patient.id)
    ) == 0
    assert db_session.scalar(
        select(func.count())
        .select_from(IntegrationIdempotencyRecord)
        .where(IntegrationIdempotencyRecord.patient_id == patient.id)
    ) == 0

    # Concurrent race: winner commits first, loser hits IntegrityError and replays winner.
    payload = _register_payload()
    winner = anonymous.post(
        "/api/integration/glucose-records", headers=_bearer(token), json=payload
    )
    assert winner.status_code == 201, winner.text
    winner_id = winner.json()["glucose_record"]["id"]

    original_scalar = Session.scalar
    original_commit = Session.commit
    state = {"missed": False, "raced": False}

    def miss_first_idempotency_check(self, statement, *args, **kwargs):
        if not state["missed"] and "integration_idempotency_records" in str(statement):
            state["missed"] = True
            return None
        return original_scalar(self, statement, *args, **kwargs)

    def raise_integrity_once(self):
        if not state["raced"] and any(
            isinstance(obj, IntegrationIdempotencyRecord) for obj in self.new
        ):
            state["raced"] = True
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
        return original_commit(self)

    monkeypatch.setattr(Session, "scalar", miss_first_idempotency_check)
    monkeypatch.setattr(Session, "commit", raise_integrity_once)
    loser = anonymous.post(
        "/api/integration/glucose-records", headers=_bearer(token), json=payload
    )
    monkeypatch.undo()

    assert state["missed"] and state["raced"]
    assert loser.status_code == 200, loser.text
    assert loser.json()["duplicate"] is True
    assert loser.json()["glucose_record"]["id"] == winner_id
    assert db_session.scalar(
        select(func.count()).select_from(GlucoseRecord).where(GlucoseRecord.patient_id == patient.id)
    ) == 1


def test_deactivated_account_and_mcp_protocol_edge_cases(world: World, db_session):
    from app.models.entities import UserAccount

    patient = world.patient()
    read_only = _create_token(patient, scopes=["glucose:read"], name="ReadOnly")["token"]
    anonymous = world.new_client()

    # Insufficient scope via MCP tools/call returns isError=True without stack trace.
    forbidden_tool = _mcp(
        anonymous,
        read_only,
        "tools/call",
        {
            "name": "myglico_register_glucose",
            "arguments": _register_payload(),
        },
        request_id="str-id",
    )
    assert forbidden_tool.status_code == 200
    assert forbidden_tool.headers["cache-control"] == "no-store, private"
    assert forbidden_tool.json()["id"] == "str-id"
    assert forbidden_tool.json()["result"]["isError"] is True
    assert "insufficient_scope" in forbidden_tool.json()["result"]["content"][0]["text"]

    # Invalid JSON -> -32700; params=[] -> -32602; Origin mismatch -> 403; null id preserved.
    bad_json = anonymous.post(
        "/api/mcp",
        headers={**_bearer(read_only), "Content-Type": "application/json"},
        content=b"{not-json",
    )
    assert bad_json.status_code == 400
    assert bad_json.json()["error"]["code"] == -32700

    bad_params = anonymous.post(
        "/api/mcp",
        headers=_bearer(read_only),
        json={"jsonrpc": "2.0", "id": None, "method": "ping", "params": []},
    )
    assert bad_params.status_code == 200
    assert bad_params.json()["id"] is None
    assert bad_params.json()["error"]["code"] == -32602

    bad_origin = anonymous.post(
        "/api/mcp",
        headers={**_bearer(read_only), "Origin": "https://evil.example"},
        json={"jsonrpc": "2.0", "id": 9, "method": "ping"},
    )
    assert bad_origin.status_code == 403

    # Deactivating the account invalidates Bearer immediately.
    account = db_session.get(UserAccount, World.account_id(patient))
    account.account_status = "suspended"
    db_session.commit()
    assert anonymous.get("/api/integration/me", headers=_bearer(read_only)).status_code == 401
    assert _mcp(anonymous, read_only, "ping").status_code == 401


def test_bearer_rate_limit_blocks_auth_failures_per_ip_without_affecting_others(world: World):
    import secrets

    patient = world.patient()
    valid_token = _create_token(patient)["token"]

    attacker_random = world.new_client()
    for _ in range(20):
        random_token = "myglico_pat_" + secrets.token_urlsafe(32)
        resp = attacker_random.get("/api/integration/me", headers=_bearer(random_token))
        assert resp.status_code == 401
    blocked = attacker_random.get(
        "/api/integration/me",
        headers=_bearer("myglico_pat_" + secrets.token_urlsafe(32)),
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1

    # Malformed attempts from one IP are rate-limited without blocking another IP
    # or a legitimate token.
    attacker_malformed = world.new_client()
    for _ in range(20):
        resp = attacker_malformed.get("/api/integration/me", headers=_bearer("not-a-token"))
        assert resp.status_code == 401
    assert attacker_malformed.get(
        "/api/integration/me", headers=_bearer("not-a-token")
    ).status_code == 429

    other_ip = world.new_client()
    assert other_ip.get("/api/integration/me", headers=_bearer("not-a-token")).status_code == 401
    assert other_ip.get("/api/integration/me", headers=_bearer(valid_token)).status_code == 200


def test_mcp_tools_call_validation_origin_and_internal_error(
    world: World, monkeypatch
):
    from app.api import integration_routes
    from app.core.config import get_settings

    patient = world.patient()
    token = _create_token(patient)["token"]
    anonymous = world.new_client()

    # Numeric notes -> -32602
    bad_notes = _mcp(
        anonymous, token, "tools/call",
        {"name": "myglico_register_glucose", "arguments": _register_payload(notes=123)},
        request_id="bad-notes",
    )
    assert bad_notes.status_code == 200
    assert bad_notes.json()["error"]["code"] == -32602

    # context_label > 80 chars -> -32602
    long_ctx = _mcp(
        anonymous, token, "tools/call",
        {"name": "myglico_register_glucose", "arguments": _register_payload(context_label="x" * 81)},
        request_id="long-ctx",
    )
    assert long_ctx.status_code == 200
    assert long_ctx.json()["error"]["code"] == -32602

    # Extra unexpected key -> -32602
    extra_key = _mcp(
        anonymous, token, "tools/call",
        {"name": "myglico_me", "arguments": {"unexpected": True}},
        request_id="extra-me",
    )
    assert extra_key.status_code == 200
    assert extra_key.json()["error"]["code"] == -32602

    extra_reg = _mcp(
        anonymous, token, "tools/call",
        {"name": "myglico_register_glucose", "arguments": _register_payload(extra_field="nope")},
        request_id="extra-reg",
    )
    assert extra_reg.status_code == 200
    assert extra_reg.json()["error"]["code"] == -32602

    # Origin scheme check respects trust_forwarded_proto.
    scheme_mismatch = anonymous.post(
        "/api/mcp",
        headers={**_bearer(token), "Origin": "http://testserver"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert scheme_mismatch.status_code == 403

    with monkeypatch.context() as m:
        m.setenv("MYGLICO_TRUST_FORWARDED_PROTO", "true")
        get_settings.cache_clear()
        try:
            forwarded_ok = anonymous.post(
                "/api/mcp",
                headers={
                    **_bearer(token),
                    "Origin": "https://testserver",
                    "X-Forwarded-Proto": "https",
                },
                json={"jsonrpc": "2.0", "id": 2, "method": "ping"},
            )
            assert forwarded_ok.status_code == 200
            forwarded_bad = anonymous.post(
                "/api/mcp",
                headers={
                    **_bearer(token),
                    "Origin": "http://testserver",
                    "X-Forwarded-Proto": "https",
                },
                json={"jsonrpc": "2.0", "id": 3, "method": "ping"},
            )
            assert forwarded_bad.status_code == 403
        finally:
            get_settings.cache_clear()
    get_settings.cache_clear()

    # Unhandled internal exception -> 500 JSON-RPC -32603 without leaking stack/message.
    def boom(*args, **kwargs):
        raise RuntimeError("sensitive internal db failure")

    monkeypatch.setattr(integration_routes, "_call_tool", boom)
    internal = _mcp(
        anonymous, token, "tools/call",
        {"name": "myglico_me", "arguments": {}},
        request_id="boom-1",
    )
    assert internal.status_code == 500
    body = internal.json()
    assert body["id"] == "boom-1"
    assert body["error"]["code"] == -32603
    assert body["error"]["message"] == "Internal error"
    assert "sensitive internal db failure" not in internal.text


def test_token_hash_rejects_malformed_hmac_key_and_blank_token_name_rejected(
    world: World, db_session, monkeypatch
):
    import pytest
    from fastapi import HTTPException

    from app.core.config import get_settings
    from app.models.entities import Patient, UserAccount
    from app.services import integration as svc

    patient = world.patient()
    resp = patient.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient),
        json={"name": "   ", "scopes": ALL_SCOPES, "current_password": patient.password},
    )
    assert resp.status_code == 422

    account = db_session.get(UserAccount, World.account_id(patient))
    patient_row = db_session.get(Patient, patient.id)
    with pytest.raises(HTTPException) as exc_info:
        svc.create_token(
            db_session, account=account, patient=patient_row,
            name="   ", scopes=ALL_SCOPES, expires_in_days=90,
        )
    assert exc_info.value.status_code == 422

    with monkeypatch.context() as m:
        m.setenv("MYGLICO_LOOKUP_HMAC_KEY", "not-valid-hex")
        get_settings.cache_clear()
        try:
            with pytest.raises(RuntimeError):
                svc.token_hash("myglico_pat_example")
        finally:
            get_settings.cache_clear()
    get_settings.cache_clear()


def test_skill_helper_download_report_and_cli_error_handling(tmp_path, monkeypatch, capsys):
    import importlib.util
    import stat
    from pathlib import Path

    script_path = Path(__file__).resolve().parents[2] / "skills" / "myglico" / "scripts" / "myglico_mcp.py"
    spec = importlib.util.spec_from_file_location("myglico_mcp", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # CLI catches Client.__init__ MyGlicoError cleanly.
    exit_code = mod.main(["--base-url", "http://evil.example", "discovery"])
    assert exit_code == 1
    captured = capsys.readouterr()
    assert "https" in captured.err

    client = mod.Client("https://myglico.vercel.app", auth="env")

    # Rejects unexpected download_path.
    monkeypatch.setattr(
        client, "call_tool",
        lambda name, args: {"download_path": "/api/integration/me", "filename": "ok.pdf"},
    )
    import pytest

    with pytest.raises(mod.MyGlicoError):
        client.download_report({}, str(tmp_path / "out.pdf"), force=False)

    # Rejects invalid filename (".." or "." or "").
    monkeypatch.setattr(client, "_request", lambda method, path: (200, {}, b"%PDF-1.4\n..."))
    for bad_name in ("..", ".", "", "/"):
        monkeypatch.setattr(
            client, "call_tool",
            lambda name, args, bn=bad_name: {
                "download_path": "/api/integration/report.pdf?preset=last_3_months",
                "filename": bn,
            },
        )
        with pytest.raises(mod.MyGlicoError):
            client.download_report({}, None, force=False)

    # Writes PDF with 0o600, refuses overwrite without --force, overwrites with --force.
    target = tmp_path / "report.pdf"
    monkeypatch.setattr(
        client, "call_tool",
        lambda name, args: {
            "download_path": "/api/integration/report.pdf?preset=last_3_months",
            "filename": "report.pdf",
        },
    )
    saved = client.download_report({}, str(target), force=False)
    assert saved["bytes"] == len(b"%PDF-1.4\n...")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    with pytest.raises(mod.MyGlicoError):
        client.download_report({}, str(target), force=False)
    client.download_report({}, str(target), force=True)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_disconnect_revokes_own_token_immediately_and_is_idempotent(world: World, db_session):
    from sqlalchemy import func, select
    from app.models.entities import ProvenanceEvent

    anon = world.new_client()
    discovery = anon.get("/api/integration/discovery")
    assert discovery.status_code == 200
    disc_data = discovery.json()
    assert disc_data["connect"]["disconnect"] == "POST /api/integration/disconnect"
    assert "POST /api/integration/disconnect" in disc_data["rest_endpoints"]

    # Missing or malformed Bearer returns 401.
    assert anon.post("/api/integration/disconnect").status_code == 401
    assert anon.post("/api/integration/disconnect", headers=_bearer("not-a-token")).status_code == 401

    patient_a = world.patient(display_name="Patient A")
    patient_b = world.patient(display_name="Patient B")

    tok_a1_resp = patient_a.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient_a),
        json={"name": "Assistant A1", "scopes": ALL_SCOPES, "current_password": patient_a.password},
    )
    assert tok_a1_resp.status_code == 201
    tok_a1 = tok_a1_resp.json()["token"]
    tok_a1_id = tok_a1_resp.json()["integration_token"]["id"]

    tok_a2_resp = patient_a.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient_a),
        json={"name": "Assistant A2", "scopes": ALL_SCOPES, "current_password": patient_a.password},
    )
    assert tok_a2_resp.status_code == 201
    tok_a2 = tok_a2_resp.json()["token"]

    tok_b1_resp = patient_b.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient_b),
        json={"name": "Assistant B1", "scopes": ALL_SCOPES, "current_password": patient_b.password},
    )
    assert tok_b1_resp.status_code == 201
    tok_b1 = tok_b1_resp.json()["token"]

    # Disconnect with A1 revokes A1 immediately.
    disc_resp = anon.post("/api/integration/disconnect", headers=_bearer(tok_a1))
    assert disc_resp.status_code == 200, disc_resp.text
    assert "no-store" in disc_resp.headers.get("cache-control", "")
    assert tok_a1 not in disc_resp.text
    body = disc_resp.json()
    assert body["disconnected"] is True
    assert body["integration_token"]["id"] == tok_a1_id
    assert body["integration_token"]["status"] == "revoked"
    assert body["integration_token"]["revoked_at"] is not None

    # Subsequent calls with A1 return 401 immediately (me, mcp, disconnect).
    assert anon.get("/api/integration/me", headers=_bearer(tok_a1)).status_code == 401
    assert _mcp(anon, tok_a1, "tools/list", {}).status_code == 401
    assert anon.post("/api/integration/disconnect", headers=_bearer(tok_a1)).status_code == 401

    # Other tokens (same account A2 and other account B1) remain active.
    assert anon.get("/api/integration/me", headers=_bearer(tok_a2)).status_code == 200
    assert anon.get("/api/integration/me", headers=_bearer(tok_b1)).status_code == 200

    # Session revoke on already-disconnected A1 is idempotent and does not duplicate audit events.
    events_before = db_session.scalar(
        select(func.count()).select_from(ProvenanceEvent).where(
            ProvenanceEvent.entity_id == tok_a1_id,
            ProvenanceEvent.activity_type == "integration_token_revoked",
        )
    )
    assert events_before == 1
    session_revoke = patient_a.client.post(
        f"/api/integration/tokens/{tok_a1_id}/revoke", headers=_csrf(patient_a)
    )
    assert session_revoke.status_code == 200
    assert session_revoke.json()["integration_token"]["status"] == "revoked"
    events_after = db_session.scalar(
        select(func.count()).select_from(ProvenanceEvent).where(
            ProvenanceEvent.entity_id == tok_a1_id,
            ProvenanceEvent.activity_type == "integration_token_revoked",
        )
    )
    assert events_after == 1


def test_revoke_token_race_does_not_duplicate_audit_event(world: World, db_session):
    from datetime import datetime
    from sqlalchemy import func, select, update
    from sqlalchemy.orm import Session
    from app.models.entities import ProvenanceEvent
    from app.models.integration import IntegrationToken
    from app.services.integration import revoke_token

    patient = world.patient(display_name="Race Patient")
    tok_resp = patient.client.post(
        "/api/integration/tokens",
        headers=_csrf(patient),
        json={"name": "Race Token", "scopes": ALL_SCOPES, "current_password": patient.password},
    )
    assert tok_resp.status_code == 201
    tok_id = tok_resp.json()["integration_token"]["id"]

    # Simulate a stale ORM instance where revoked_at is still None in memory,
    # while a concurrent session has already set revoked_at in the database.
    stale_token = db_session.get(IntegrationToken, tok_id)
    assert stale_token is not None
    assert stale_token.revoked_at is None

    with Session(bind=db_session.get_bind()) as concurrent_db:
        concurrent_db.execute(
            update(IntegrationToken)
            .where(IntegrationToken.id == tok_id)
            .values(revoked_at=datetime.utcnow())
            .execution_options(synchronize_session=False)
        )
        concurrent_db.commit()

    assert stale_token.revoked_at is None

    revoked = revoke_token(db_session, stale_token, actor_user_id=stale_token.user_account_id)
    assert revoked.revoked_at is not None

    event_count = db_session.scalar(
        select(func.count()).select_from(ProvenanceEvent).where(
            ProvenanceEvent.entity_id == tok_id,
            ProvenanceEvent.activity_type == "integration_token_revoked",
        )
    )
    assert event_count == 0


def test_report_prepare_plus_download_consumes_single_quota_and_audits_download(world: World, db_session):
    from sqlalchemy import func, select
    from app.models.entities import ProvenanceEvent

    patient = world.patient(display_name="Quota Report Patient")
    token = _create_token(patient)["token"]
    anonymous = world.new_client()

    created = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json=_register_payload(),
    )
    assert created.status_code == 201, created.text

    # 10 full report flows (MCP prepare + REST download) must all succeed because
    # prepare no longer consumes the 10/min integration_report download bucket.
    for idx in range(10):
        prep = _mcp(
            anonymous,
            token,
            "tools/call",
            {"name": "myglico_report_pdf", "arguments": {"preset": "last_3_months", "lang": "pt-BR"}},
            request_id=100 + idx,
        )
        assert prep.status_code == 200, prep.text
        prep_result = prep.json()["result"]
        assert prep_result["isError"] is False
        dl = anonymous.get(prep_result["structuredContent"]["download_path"], headers=_bearer(token))
        assert dl.status_code == 200, dl.text
        assert dl.content.startswith(b"%PDF")

    # 11th download in the same window is still blocked with 429 + Retry-After.
    prep_11 = _mcp(
        anonymous,
        token,
        "tools/call",
        {"name": "myglico_report_pdf", "arguments": {"preset": "last_3_months", "lang": "pt-BR"}},
        request_id=111,
    )
    assert prep_11.status_code == 200, prep_11.text
    dl_11 = anonymous.get(
        prep_11.json()["result"]["structuredContent"]["download_path"],
        headers=_bearer(token),
    )
    assert dl_11.status_code == 429
    assert dl_11.json()["detail"] == "rate_limited"
    assert int(dl_11.headers["retry-after"]) >= 1

    # Audit records only the 10 actual downloads, not the 11th prepare or blocked 429.
    audit_count = db_session.scalar(
        select(func.count()).select_from(ProvenanceEvent).where(
            ProvenanceEvent.entity_id == patient.id,
            ProvenanceEvent.activity_type == "integration_report_downloaded",
        )
    )
    assert audit_count == 10


def test_report_prepare_has_dedicated_abuse_rate_limit(world: World):
    patient = world.patient(display_name="Prepare Limit Patient")
    token = _create_token(patient)["token"]
    anonymous = world.new_client()

    created = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token),
        json=_register_payload(),
    )
    assert created.status_code == 201, created.text

    for idx in range(30):
        prep = _mcp(
            anonymous,
            token,
            "tools/call",
            {"name": "myglico_report_pdf", "arguments": {"preset": "last_3_months", "lang": "pt-BR"}},
            request_id=200 + idx,
        )
        assert prep.status_code == 200, prep.text
        assert prep.json()["result"]["isError"] is False

    blocked = _mcp(
        anonymous,
        token,
        "tools/call",
        {"name": "myglico_report_pdf", "arguments": {"preset": "last_3_months", "lang": "pt-BR"}},
        request_id=231,
    )
    assert blocked.status_code == 200
    assert blocked.json()["result"]["isError"] is True
    assert blocked.json()["result"]["structuredContent"]["error"] == "rate_limited"
    assert blocked.json()["result"]["structuredContent"]["retry_after"] >= 1


def test_report_rate_limits_are_shared_across_tokens_of_same_account(world: World):
    patient = world.patient(display_name="Shared Quota Patient")
    token_a = _create_token(patient, name="Token A")["token"]
    token_b = _create_token(patient, name="Token B")["token"]
    anonymous = world.new_client()

    created = anonymous.post(
        "/api/integration/glucose-records",
        headers=_bearer(token_a),
        json=_register_payload(),
    )
    assert created.status_code == 201, created.text

    # 10 report downloads across two tokens of the same account exhaust the 10/min bucket.
    for idx in range(10):
        tok = token_a if idx % 2 == 0 else token_b
        dl = anonymous.get(
            "/api/integration/report.pdf?preset=last_3_months&lang=pt-BR",
            headers=_bearer(tok),
        )
        assert dl.status_code == 200, dl.text

    blocked_dl = anonymous.get(
        "/api/integration/report.pdf?preset=last_3_months&lang=pt-BR",
        headers=_bearer(token_b),
    )
    assert blocked_dl.status_code == 429
    assert blocked_dl.json()["detail"] == "rate_limited"

    # 30 report prepares across two tokens of the same account exhaust the 30/min bucket.
    for idx in range(30):
        tok = token_a if idx % 2 == 0 else token_b
        prep = _mcp(
            anonymous,
            tok,
            "tools/call",
            {"name": "myglico_report_pdf", "arguments": {"preset": "last_3_months", "lang": "pt-BR"}},
            request_id=300 + idx,
        )
        assert prep.status_code == 200, prep.text
        assert prep.json()["result"]["isError"] is False

    blocked_prep = _mcp(
        anonymous,
        token_b,
        "tools/call",
        {"name": "myglico_report_pdf", "arguments": {"preset": "last_3_months", "lang": "pt-BR"}},
        request_id=331,
    )
    assert blocked_prep.status_code == 200
    assert blocked_prep.json()["result"]["isError"] is True
    assert blocked_prep.json()["result"]["structuredContent"]["error"] == "rate_limited"
    assert blocked_prep.json()["result"]["structuredContent"]["retry_after"] >= 1
