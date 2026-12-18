"""Item 1: only the patient themselves may register glucose readings."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.api import glico_routes
from app.models.entities import GlucoseRecord
from conftest import World


def _glico_csrf(actor):
    response = actor.client.get("/api/glico/csrf")
    assert response.status_code == 200, response.text
    return {"x-myglico-csrf": response.json()["token"], "origin": "https://testserver"}


def test_doctor_cannot_register_manual_glucose_record_for_linked_patient(db_session, world: World):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)

    before_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )
    response = doctor.client.post(
        f"/api/patients/{patient.id}/glucose-records",
        json={
            "measured_at": "2026-10-13T08:30:00",
            "glucose_mg_dl": 122.0,
            "context_label": "pre_breakfast",
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "only_patient_can_register"

    after_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )
    assert after_count == before_count


def test_doctor_cannot_create_glico_glucose_proposal_even_without_unit(db_session, world: World):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)

    headers = _glico_csrf(doctor)
    conv = doctor.client.post(
        "/api/glico/conversations",
        headers=headers,
        json={"locale": "pt-BR", "client_request_id": str(uuid.uuid4())},
    )
    assert conv.status_code == 201, conv.text
    conv_id = conv.json()["id"]
    ctx_ver = conv.json()["context_version"]

    selected = doctor.client.patch(
        f"/api/glico/conversations/{conv_id}/context",
        headers=headers,
        json={"version": ctx_ver, "patient_id": patient.id},
    )
    assert selected.status_code == 200, selected.text
    ctx_ver = selected.json()["context_version"]

    before_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )

    for text in ("128 mg/dL", "145"):
        res = doctor.client.post(
            f"/api/glico/conversations/{conv_id}/messages",
            headers=headers,
            json={
                "text": text,
                "context_version": ctx_ver,
                "client_request_id": str(uuid.uuid4()),
            },
        )
        assert res.status_code == 403, res.text
        assert res.json()["detail"] == "only_patient_can_register"

    after_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )
    assert after_count == before_count


def test_patient_can_register_own_reading_but_not_for_another_patient(db_session, world: World):
    patient_a = world.patient()
    patient_b = world.patient()

    ok = patient_a.client.post(
        f"/api/patients/{patient_a.id}/glucose-records",
        json={
            "measured_at": "2026-10-13T09:00:00",
            "glucose_mg_dl": 115.0,
            "context_label": "fasting",
        },
    )
    assert ok.status_code == 201, ok.text

    before_b = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient_b.id)
    )
    denied = patient_a.client.post(
        f"/api/patients/{patient_b.id}/glucose-records",
        json={
            "measured_at": "2026-10-13T09:05:00",
            "glucose_mg_dl": 130.0,
        },
    )
    assert denied.status_code in (403, 404)
    after_b = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient_b.id)
    )
    assert after_b == before_b


def test_doctor_audio_glucose_returns_403_only_patient_can_register_and_writes_nothing(
    db_session, world: World, monkeypatch
):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)

    headers = _glico_csrf(doctor)
    conv = doctor.client.post(
        "/api/glico/conversations",
        headers=headers,
        json={"locale": "pt-BR", "client_request_id": str(uuid.uuid4())},
    )
    assert conv.status_code == 201, conv.text
    conv_id = conv.json()["id"]
    ctx_ver = conv.json()["context_version"]

    selected = doctor.client.patch(
        f"/api/glico/conversations/{conv_id}/context",
        headers=headers,
        json={"version": ctx_ver, "patient_id": patient.id},
    )
    assert selected.status_code == 200, selected.text
    ctx_ver = selected.json()["context_version"]

    settings = glico_routes.get_settings()
    monkeypatch.setattr(settings, "glico_audio_enabled", True)
    monkeypatch.setattr(settings, "glico_media_global_jobs", 2)
    monkeypatch.setattr(settings, "glico_media_worker_url", "http://worker.local")
    monkeypatch.setattr(settings, "glico_media_worker_secret", "test-secret-" + "x" * 32)
    monkeypatch.setattr(settings, "gemini_api_key", "dummy-key")

    class _FakeStreamResponse:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._bytes = json.dumps(payload).encode("utf-8")

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def aiter_bytes(self):
            yield self._bytes

    worker_payload = {
        "engine": "whisper-test",
        "text": "glicemia cento e vinte",
        "assessment": {
            "needs_clarification": False,
            "status": "review_required",
            "clarification_reasons": [],
            "candidate_value_mg_dl": 120.0,
            "candidate_confidence": 0.95,
            "confidence_threshold": 0.5,
            "candidate_original_value": 120.0,
            "candidate_unit": "mg/dL",
        },
    }

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, *args, **kwargs):
            return _FakeStreamResponse(worker_payload)

    monkeypatch.setattr(glico_routes.httpx, "AsyncClient", _FakeAsyncClient)

    before_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )

    # Case 1: worker returns trusted_value -> 403 only_patient_can_register
    res1 = doctor.client.post(
        f"/api/glico/conversations/{conv_id}/extract/audio",
        headers={
            **headers,
            "Content-Type": "application/octet-stream",
            "x-glico-context-version": str(ctx_ver),
            "x-glico-request-id": str(uuid.uuid4()),
        },
        content=b"RIFF\x00\x00\x00\x00WAVEfmt ",
    )
    assert res1.status_code == 403, res1.text
    assert res1.json()["detail"] == "only_patient_can_register"

    # Case 2: worker has no trusted_value, LLM detects record_reading -> 403 not swallowed
    worker_payload["assessment"] = {"confidence": 0.1}
    monkeypatch.setattr(
        glico_routes,
        "_language_model_result",
        lambda *_a, **_kw: glico_routes.ensure_patient_can_register_glucose(
            _a[2], _a[1].patient_id
        ),
    )
    res2 = doctor.client.post(
        f"/api/glico/conversations/{conv_id}/extract/audio",
        headers={
            **headers,
            "Content-Type": "application/octet-stream",
            "x-glico-context-version": str(ctx_ver),
            "x-glico-request-id": str(uuid.uuid4()),
        },
        content=b"RIFF\x00\x00\x00\x00WAVEfmt ",
    )
    assert res2.status_code == 403, res2.text
    assert res2.json()["detail"] == "only_patient_can_register"

    after_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )
    assert after_count == before_count


def test_doctor_can_still_read_patient_and_download_pdf_after_write_block(
    db_session, world: World
):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)

    ok_post = patient.client.post(
        f"/api/patients/{patient.id}/glucose-records",
        json={
            "measured_at": "2026-10-13T09:00:00",
            "glucose_mg_dl": 118.0,
            "context_label": "fasting",
        },
    )
    assert ok_post.status_code == 201

    detail = doctor.client.get(f"/api/patients/{patient.id}")
    assert detail.status_code == 200, detail.text

    pdf = doctor.client.get(
        f"/api/patients/{patient.id}/report.pdf?start_date=2026-10-01&end_date=2026-10-31&lang=pt-BR"
    )
    assert pdf.status_code == 200, pdf.text
    assert pdf.headers["content-type"].startswith("application/pdf")
    assert pdf.content.startswith(b"%PDF")


def _setup_doctor_conv(doctor, patient):
    headers = _glico_csrf(doctor)
    conv = doctor.client.post(
        "/api/glico/conversations",
        headers=headers,
        json={"locale": "pt-BR", "client_request_id": str(uuid.uuid4())},
    )
    assert conv.status_code == 201, conv.text
    conv_id = conv.json()["id"]
    ctx_ver = conv.json()["context_version"]
    selected = doctor.client.patch(
        f"/api/glico/conversations/{conv_id}/context",
        headers=headers,
        json={"version": ctx_ver, "patient_id": patient.id},
    )
    assert selected.status_code == 200, selected.text
    return headers, conv_id, selected.json()["context_version"]


def test_doctor_out_of_range_number_without_unit_does_not_false_403(db_session, world: World):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)
    headers, conv_id, ctx_ver = _setup_doctor_conv(doctor, patient)

    for text in ("ano 2026", "800"):
        res = doctor.client.post(
            f"/api/glico/conversations/{conv_id}/messages",
            headers=headers,
            json={
                "text": text,
                "context_version": ctx_ver,
                "client_request_id": str(uuid.uuid4()),
            },
        )
        assert res.status_code == 200, res.text
        assert res.json()["type"] == "help"


def test_doctor_audio_without_llm_reliable_text_returns_403_and_writes_nothing(
    db_session, world: World, monkeypatch
):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)
    headers, conv_id, ctx_ver = _setup_doctor_conv(doctor, patient)

    settings = glico_routes.get_settings()
    monkeypatch.setattr(settings, "glico_audio_enabled", True)
    monkeypatch.setattr(settings, "glico_media_global_jobs", 2)
    monkeypatch.setattr(settings, "glico_media_worker_url", "http://worker.local")
    monkeypatch.setattr(settings, "glico_media_worker_secret", "test-secret-" + "x" * 32)
    monkeypatch.setattr(settings, "gemini_api_key", None)

    class _FakeStreamResponse:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._bytes = json.dumps(payload).encode("utf-8")

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def aiter_bytes(self):
            yield self._bytes

    worker_payload = {
        "engine": "whisper-test",
        "text": "145",
        "assessment": {"confidence": 0.1},
    }

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, *args, **kwargs):
            return _FakeStreamResponse(worker_payload)

    monkeypatch.setattr(glico_routes.httpx, "AsyncClient", _FakeAsyncClient)
    before_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )

    res = doctor.client.post(
        f"/api/glico/conversations/{conv_id}/extract/audio",
        headers={
            **headers,
            "Content-Type": "application/octet-stream",
            "x-glico-context-version": str(ctx_ver),
            "x-glico-request-id": str(uuid.uuid4()),
        },
        content=b"RIFF\x00\x00\x00\x00WAVEfmt ",
    )
    assert res.status_code == 403, res.text
    assert res.json()["detail"] == "only_patient_can_register"

    after_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )
    assert after_count == before_count


def test_doctor_image_extract_returns_403_only_patient_can_register(
    db_session, world: World, monkeypatch
):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)
    headers, conv_id, ctx_ver = _setup_doctor_conv(doctor, patient)

    settings = glico_routes.get_settings()
    monkeypatch.setattr(settings, "glico_photo_enabled", True)
    monkeypatch.setattr(settings, "glico_media_global_jobs", 2)
    monkeypatch.setattr(settings, "glico_media_worker_url", "http://worker.local")
    monkeypatch.setattr(settings, "glico_media_worker_secret", "test-secret-" + "x" * 32)

    class _FakeStreamResponse:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._bytes = json.dumps(payload).encode("utf-8")

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def aiter_bytes(self):
            yield self._bytes

    worker_payload = {
        "engine": "ocr-test",
        "candidates": [{"text": "124"}],
        "assessment": {
            "needs_clarification": False,
            "status": "review_required",
            "clarification_reasons": [],
            "candidate_value_mg_dl": 124.0,
            "candidate_confidence": 0.96,
            "confidence_threshold": 0.5,
            "candidate_original_value": 124.0,
            "candidate_unit": "mg/dL",
        },
    }

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, *args, **kwargs):
            return _FakeStreamResponse(worker_payload)

    monkeypatch.setattr(glico_routes.httpx, "AsyncClient", _FakeAsyncClient)
    before_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )

    res = doctor.client.post(
        f"/api/glico/conversations/{conv_id}/extract/image",
        headers={
            **headers,
            "Content-Type": "application/octet-stream",
            "x-glico-context-version": str(ctx_ver),
            "x-glico-request-id": str(uuid.uuid4()),
        },
        content=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
    )
    assert res.status_code == 403, res.text
    assert res.json()["detail"] == "only_patient_can_register"

    after_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )
    assert after_count == before_count


def test_doctor_blocked_on_patch_and_confirm_glucose_single_proposal(db_session, world: World):
    from app.models.glico import GlicoConversation

    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)
    headers, conv_id, ctx_ver = _setup_doctor_conv(doctor, patient)

    conv_row = db_session.get(GlicoConversation, conv_id)
    created = glico_routes._make_proposal(db_session, conv_row, "120 mg/dL")
    db_session.commit()
    proposal = created["proposal"]

    before_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )

    patch_valid = doctor.client.patch(
        f"/api/glico/proposals/{proposal['id']}",
        headers=headers,
        json={
            "version": proposal["version"],
            "context_version": ctx_ver,
            "fields": {"glucose_mg_dl": 135},
        },
    )
    assert patch_valid.status_code == 403, patch_valid.text
    assert patch_valid.json()["detail"] == "only_patient_can_register"

    patch_invalid_fields = doctor.client.patch(
        f"/api/glico/proposals/{proposal['id']}",
        headers=headers,
        json={
            "version": proposal["version"],
            "context_version": ctx_ver,
            "fields": {"unknown_field": "nope"},
        },
    )
    assert patch_invalid_fields.status_code == 403, patch_invalid_fields.text
    assert patch_invalid_fields.json()["detail"] == "only_patient_can_register"

    confirm = doctor.client.post(
        f"/api/glico/proposals/{proposal['id']}/confirm",
        headers=headers,
        json={
            "version": proposal["version"],
            "context_version": ctx_ver,
            "idempotency_key": str(uuid.uuid4()),
        },
    )
    assert confirm.status_code == 403, confirm.text
    assert confirm.json()["detail"] == "only_patient_can_register"

    after_count = db_session.scalar(
        select(func.count(GlucoseRecord.id)).where(GlucoseRecord.patient_id == patient.id)
    )
    assert after_count == before_count


def test_doctor_blocked_on_integration_and_mcp_glucose_write(db_session, world: World):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)

    tok_res = doctor.client.post(
        "/api/integration/tokens",
        headers=_glico_csrf(doctor),
        json={"name": "Doctor token", "scopes": ["glucose:write"], "current_password": doctor.password},
    )
    assert tok_res.status_code == 403

    start = world.new_client().post("/api/integration/connect/start")
    assert start.status_code == 200
    code = start.json()["activation_path"].split("code=")[-1]
    activate = doctor.client.post(
        "/api/integration/connect/activate",
        headers=_glico_csrf(doctor),
        json={"code": code},
    )
    assert activate.status_code == 403
    assert activate.json()["detail"] == "patient_only"

    mcp = doctor.client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "myglico_register_glucose",
                "arguments": {
                    "glucose_mg_dl": 120,
                    "measured_at": datetime.now(timezone.utc).isoformat(),
                    "user_confirmed": True,
                    "idempotency_key": str(uuid.uuid4()),
                },
            },
        },
    )
    assert mcp.status_code in (401, 403)


def test_doctor_preserves_investigations_and_link_after_write_block(db_session, world: World):
    patient = world.patient()
    doctor = world.doctor()
    world.active_link(patient, doctor)
    headers, conv_id, ctx_ver = _setup_doctor_conv(doctor, patient)

    blocked = doctor.client.post(
        f"/api/glico/conversations/{conv_id}/messages",
        headers=headers,
        json={
            "text": "128 mg/dL",
            "context_version": ctx_ver,
            "client_request_id": str(uuid.uuid4()),
        },
    )
    assert blocked.status_code == 403

    inv = doctor.client.post(
        "/api/investigations",
        json={
            "patient_id": patient.id,
            "title": "Check fasting",
            "initial_message": "How was breakfast?",
        },
    )
    assert inv.status_code == 201, inv.text

    query_inv = doctor.client.post(
        f"/api/glico/conversations/{conv_id}/messages",
        headers=headers,
        json={
            "text": "questionamentos",
            "context_version": ctx_ver,
            "client_request_id": str(uuid.uuid4()),
        },
    )
    assert query_inv.status_code == 200, query_inv.text

    detail = doctor.client.get(f"/api/patients/{patient.id}")
    assert detail.status_code == 200, detail.text
