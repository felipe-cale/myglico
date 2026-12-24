from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
from unittest.mock import patch

import pytest

from app.core.rate_limit import reset_for_tests as reset_rate_limit
from app.db.session import SessionLocal
from app.models.entities import (
    Doctor,
    GlucoseRecord,
    GlucoseRecordSource,
    Patient,
    PatientDoctorLink,
    ProvenanceEvent,
    UserAccount,
)
from app.services.fhir_export import (
    BR_CORE_OBSERVATION_PROFILE,
    BR_CORE_PATIENT_PROFILE,
)
from app.services.fhir_export_query import FHIR_EXPORT_ACTIVITY_TYPE
from app.services.fhir_identifiers import CNS_SYSTEM, CPF_SYSTEM
from app.services.manual_entry import create_manual_glucose_record


def _make_cpf(nine_digits: str) -> str:
    d1 = (sum(int(nine_digits[i]) * (10 - i) for i in range(9)) * 10) % 11
    if d1 == 10:
        d1 = 0
    ten = nine_digits + str(d1)
    d2 = (sum(int(ten[i]) * (11 - i) for i in range(10)) * 10) % 11
    if d2 == 10:
        d2 = 0
    return ten + str(d2)


def _make_cns_cadsus(fourteen_digits: str) -> str:
    partial = sum(int(fourteen_digits[i]) * (15 - i) for i in range(14))
    dv = (11 - (partial % 11)) % 11
    return f"{fourteen_digits}{dv}"


def _csrf_headers(client) -> dict[str, str]:
    resp = client.get("/api/patients/fhir-export/csrf")
    assert resp.status_code == 200
    return {
        "Origin": "https://testserver",
        "X-MyGlico-CSRF": resp.json()["token"],
    }


def _link_active(world, patient_id: str, doctor_id: str) -> str:
    with SessionLocal() as db:
        link = PatientDoctorLink(
            patient_id=patient_id,
            doctor_id=doctor_id,
            status="ACTIVE",
            open_pair_key="open",
        )
        db.add(link)
        db.commit()
        return link.id


def test_fhir_ca01_ca02_ca13_ca14_doctor_exports_cpf_and_cns_and_audits(world):
    reset_rate_limit()
    patient = world.patient()
    doctor = world.doctor()
    _link_active(world, patient.id, doctor.id)

    with SessionLocal() as db:
        pat = db.get(Patient, patient.id)
        create_manual_glucose_record(
            db,
            patient=pat,
            measured_at=datetime(2026, 12, 10, 11, 30, 0),
            glucose_mg_dl=118.0,
            context_label="pre_breakfast",
            notes="Sensitive note must never be exported",
            actor_user_id=pat.user_account_id,
        )

    cpf = _make_cpf("529982247")
    headers = _csrf_headers(doctor.client)
    resp = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/fhir+json")
    assert resp.headers["content-disposition"] == 'attachment; filename="myglico-fhir-2026-12-10-2026-12-10.json"'
    assert "no-store" in resp.headers["cache-control"]
    assert resp.headers["x-content-type-options"] == "nosniff"

    bundle = resp.json()
    assert bundle["resourceType"] == "Bundle"
    assert bundle["type"] == "collection"
    pat_res = bundle["entry"][0]["resource"]
    assert pat_res["meta"]["profile"] == [BR_CORE_PATIENT_PROFILE]
    assert bundle["entry"][1]["resource"]["meta"]["profile"] == [BR_CORE_OBSERVATION_PROFILE]
    assert "meta" not in bundle["entry"][2]["resource"]
    assert pat_res["identifier"] == [
        {
            "use": "official",
            "type": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v2-0203", "code": "TAX"}]},
            "system": CPF_SYSTEM,
            "value": cpf,
        }
    ]
    raw_text = resp.text
    assert "Sensitive note" not in raw_text
    assert raw_text.count(cpf) == 1

    # CA-02: CNS provisional (temp)
    cns = _make_cns_cadsus("70000000000002")
    resp_cns = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cns",
            "identifier_value": cns,
            "cns_use": "temp",
            "confirmed": True,
        },
    )
    assert resp_cns.status_code == 200
    cns_bundle = resp_cns.json()
    assert cns_bundle["entry"][0]["resource"]["identifier"][0]["system"] == CNS_SYSTEM
    assert cns_bundle["entry"][0]["resource"]["identifier"][0]["use"] == "temp"
    assert cpf not in resp_cns.text

    # CA-14: ProvenanceEvent audit recorded without CPF/CNS
    with SessionLocal() as db:
        events = db.query(ProvenanceEvent).filter(
            ProvenanceEvent.activity_type == FHIR_EXPORT_ACTIVITY_TYPE,
            ProvenanceEvent.entity_id == patient.id,
        ).all()
        assert len(events) == 2
        for ev in events:
            meta_str = json.dumps(ev.metadata_json)
            assert cpf not in meta_str
            assert cns not in meta_str
            assert ev.metadata_json["confirmation"] is True
            assert ev.metadata_json["eligible_count"] == 1


def test_fhir_ca03_ca04_authorization_and_csrf_boundaries(world):
    reset_rate_limit()
    patient = world.patient()
    doctor = world.doctor()
    stranger_doctor = world.doctor()

    with SessionLocal() as db:
        pat = db.get(Patient, patient.id)
        create_manual_glucose_record(
            db,
            patient=pat,
            measured_at=datetime(2026, 12, 10, 11, 0, 0),
            glucose_mg_dl=105.0,
            actor_user_id=pat.user_account_id,
        )

    cpf = _make_cpf("111444777")
    payload = {
        "start_date": "2026-12-10",
        "end_date": "2026-12-10",
        "identifier_type": "cpf",
        "identifier_value": cpf,
        "confirmed": True,
    }

    # Unauthenticated -> 401/403 (CSRF runs after session or require_session)
    anon = world.new_client()
    assert anon.post(f"/api/patients/{patient.id}/report.fhir.json", json=payload).status_code == 401

    # Authorization: Bearer header is rejected on both CSRF and export routes
    assert anon.get(
        "/api/patients/fhir-export/csrf",
        headers={"Authorization": "Bearer fake-mcp-or-oauth-token"},
    ).status_code == 401
    assert anon.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers={
            "Authorization": "Bearer fake-mcp-or-oauth-token",
            "Origin": "https://testserver",
        },
        json=payload,
    ).status_code == 401

    # PENDING link -> 404 (indistinguishable from absent patient)
    with SessionLocal() as db:
        pending_link = PatientDoctorLink(
            patient_id=patient.id,
            doctor_id=stranger_doctor.id,
            status="PENDING",
            open_pair_key="open",
        )
        db.add(pending_link)
        db.commit()
    stranger_headers = _csrf_headers(stranger_doctor.client)
    assert stranger_doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=stranger_headers,
        json=payload,
    ).status_code == 404
    with SessionLocal() as db:
        db.query(PatientDoctorLink).filter(
            PatientDoctorLink.patient_id == patient.id,
            PatientDoctorLink.doctor_id == stranger_doctor.id,
        ).delete()
        db.commit()

    # Unlinked doctor -> 404 (indistinguishable from absent patient)
    assert stranger_doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=stranger_headers,
        json=payload,
    ).status_code == 404
    assert stranger_doctor.client.post(
        "/api/patients/00000000-0000-4000-8000-000000000000/report.fhir.json",
        headers=stranger_headers,
        json=payload,
    ).status_code == 404

    # Cross-origin -> 403
    doc_headers = _csrf_headers(doctor.client)
    resp_cross = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers={"Origin": "https://evil.example", "X-MyGlico-CSRF": doc_headers["X-MyGlico-CSRF"]},
        json=payload,
    )
    assert resp_cross.status_code == 403

    # CA-04: Link active then revoked -> 404
    link_id = _link_active(world, patient.id, doctor.id)
    with SessionLocal() as db:
        link = db.get(PatientDoctorLink, link_id)
        link.status = "REVOKED"
        link.open_pair_key = None
        db.commit()
    assert doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=doc_headers,
        json=payload,
    ).status_code == 404


def test_fhir_ca05_ca06_sanitized_422_and_zero_persistence_or_logs(world, caplog):
    reset_rate_limit()
    patient = world.patient()
    doctor = world.doctor()
    _link_active(world, patient.id, doctor.id)

    with SessionLocal() as db:
        pat = db.get(Patient, patient.id)
        create_manual_glucose_record(
            db,
            patient=pat,
            measured_at=datetime(2026, 12, 10, 11, 0, 0),
            glucose_mg_dl=102.0,
            actor_user_id=pat.user_account_id,
        )

    headers = _csrf_headers(doctor.client)
    bad_cpf = "98765432101"
    with caplog.at_level(logging.DEBUG):
        resp_bad = doctor.client.post(
            f"/api/patients/{patient.id}/report.fhir.json",
            headers=headers,
            json={
                "start_date": "2026-12-10",
                "end_date": "2026-12-10",
                "identifier_type": "cpf",
                "identifier_value": bad_cpf,
                "confirmed": True,
            },
        )
        assert resp_bad.status_code == 422
        assert bad_cpf not in resp_bad.text

        # Extra field + malformed pydantic 422
        resp_extra = doctor.client.post(
            f"/api/patients/{patient.id}/report.fhir.json",
            headers=headers,
            json={
                "start_date": "2026-12-10",
                "end_date": "2026-12-10",
                "identifier_type": "cpf",
                "identifier_value": bad_cpf,
                "confirmed": True,
                "unexpected": "secret",
            },
        )
        assert resp_extra.status_code == 422
        assert bad_cpf not in resp_extra.text
        assert "secret" not in resp_extra.text

    assert bad_cpf not in caplog.text

    # Confirm no audit event written on failed export
    with SessionLocal() as db:
        assert db.query(ProvenanceEvent).filter(
            ProvenanceEvent.activity_type == FHIR_EXPORT_ACTIVITY_TYPE,
            ProvenanceEvent.entity_id == patient.id,
        ).count() == 0


def test_fhir_ca07_ca08_ca09_ca13_timezone_dataset_exclusion_and_limits(world):
    reset_rate_limit()
    patient = world.patient()
    doctor = world.doctor()
    _link_active(world, patient.id, doctor.id)

    with SessionLocal() as db:
        pat = db.get(Patient, patient.id)
        # 2026-12-10 23:30 America/Sao_Paulo (-03:00) == 2026-12-11 02:30 UTC
        create_manual_glucose_record(
            db,
            patient=pat,
            measured_at=datetime(2026, 12, 10, 23, 30, 0),
            glucose_mg_dl=130.0,
            actor_user_id=pat.user_account_id,
        )
        # Dataset / UCI record in same day must be excluded
        ds_rec = GlucoseRecord(
            patient_id=patient.id,
            measured_at=datetime(2026, 12, 10, 15, 0, 0),
            glucose_mg_dl=200.0,
        )
        db.add(ds_rec)
        db.flush()
        db.add(
            GlucoseRecordSource(
                glucose_record_id=ds_rec.id,
                source_type="dataset",
            )
        )
        # Mixed manual + dataset sources on the same record must also be excluded
        mixed_rec = GlucoseRecord(
            patient_id=patient.id,
            measured_at=datetime(2026, 12, 10, 16, 0, 0),
            glucose_mg_dl=215.0,
        )
        db.add(mixed_rec)
        db.flush()
        db.add_all(
            [
                GlucoseRecordSource(
                    glucose_record_id=mixed_rec.id,
                    source_type="manual",
                    actor_user_id=pat.user_account_id,
                ),
                GlucoseRecordSource(
                    glucose_record_id=mixed_rec.id,
                    source_type="dataset",
                ),
            ]
        )
        db.commit()

    headers = _csrf_headers(doctor.client)
    cpf = _make_cpf("529982247")

    # Querying 2026-12-10 local includes the 23:30 local reading and excludes dataset reading
    resp = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp.status_code == 200
    bundle = resp.json()
    obs = [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Observation"]
    assert len(obs) == 1
    assert obs[0]["valueQuantity"]["value"] == 130.0

    # Day with no eligible readings -> 422 fhir_no_eligible_readings
    resp_empty = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-09",
            "end_date": "2026-12-09",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp_empty.status_code == 422
    assert resp_empty.json()["detail"] == "fhir_no_eligible_readings"

    # Inverted period -> 400
    resp_inv = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-11",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp_inv.status_code == 400

    # Over 366 days -> 413 fhir_export_too_large
    resp_large = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2025-01-01",
            "end_date": "2026-12-31",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp_large.status_code == 413
    assert resp_large.json()["detail"] == "fhir_export_too_large"


def test_fhir_demo_and_inactive_accounts_can_export(world):
    reset_rate_limit()
    patient = world.patient()
    doctor = world.doctor()
    _link_active(world, patient.id, doctor.id)

    with SessionLocal() as db:
        pat = db.get(Patient, patient.id)
        create_manual_glucose_record(
            db,
            patient=pat,
            measured_at=datetime(2026, 12, 10, 12, 0, 0),
            glucose_mg_dl=110.0,
            actor_user_id=pat.user_account_id,
        )
        doc_acc = db.get(UserAccount, db.get(Doctor, doctor.id).user_account_id)
        doc_acc.is_demo = True
        db.commit()

    headers = _csrf_headers(doctor.client)
    cpf = _make_cpf("529982247")
    payload = {
        "start_date": "2026-12-10",
        "end_date": "2026-12-10",
        "identifier_type": "cpf",
        "identifier_value": cpf,
        "confirmed": True,
    }

    resp_demo_doc = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json=payload,
    )
    assert resp_demo_doc.status_code == 200
    assert "application/fhir+json" in resp_demo_doc.headers.get("content-type", "")
    assert "attachment" in resp_demo_doc.headers.get("content-disposition", "")
    assert resp_demo_doc.json()["resourceType"] == "Bundle"

    # Mark doctor profile as demo (account active, doctor.is_demo=True) -> 200
    with SessionLocal() as db:
        db.get(UserAccount, db.get(Doctor, doctor.id).user_account_id).is_demo = False
        db.get(Doctor, doctor.id).is_demo = True
        db.commit()

    resp_demo_doc_profile = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json=payload,
    )
    assert resp_demo_doc_profile.status_code == 200
    assert "application/fhir+json" in resp_demo_doc_profile.headers.get("content-type", "")
    assert resp_demo_doc_profile.json()["resourceType"] == "Bundle"

    # Unmark demo doctor, mark demo patient -> 200
    with SessionLocal() as db:
        db.get(Doctor, doctor.id).is_demo = False
        db.get(UserAccount, db.get(Patient, patient.id).user_account_id).is_demo = True
        db.commit()

    resp_demo_pat = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json=payload,
    )
    assert resp_demo_pat.status_code == 200
    assert "application/fhir+json" in resp_demo_pat.headers.get("content-type", "")
    assert "attachment" in resp_demo_pat.headers.get("content-disposition", "")
    assert resp_demo_pat.json()["resourceType"] == "Bundle"

    # Mark patient account inactive -> 200
    with SessionLocal() as db:
        pat_acc = db.get(UserAccount, db.get(Patient, patient.id).user_account_id)
        pat_acc.is_demo = False
        pat_acc.account_status = "inactive"
        db.commit()

    resp_inactive_pat = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json=payload,
    )
    assert resp_inactive_pat.status_code == 200
    assert "application/fhir+json" in resp_inactive_pat.headers.get("content-type", "")
    assert resp_inactive_pat.json()["resourceType"] == "Bundle"

    # Inactive doctor session is still rejected by global require_session (401)
    with SessionLocal() as db:
        doc_acc = db.get(UserAccount, db.get(Doctor, doctor.id).user_account_id)
        doc_acc.account_status = "inactive"
        db.commit()

    resp_inactive_doc = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json=payload,
    )
    assert resp_inactive_doc.status_code == 401


def test_fhir_ca14_audit_commit_failure_rolls_back_and_blocks_file(world, monkeypatch):
    from sqlalchemy.orm import Session as OrmSession
    from starlette.testclient import TestClient

    reset_rate_limit()
    patient = world.patient()
    doctor = world.doctor()
    _link_active(world, patient.id, doctor.id)

    with SessionLocal() as db:
        pat = db.get(Patient, patient.id)
        create_manual_glucose_record(
            db,
            patient=pat,
            measured_at=datetime(2026, 12, 11, 10, 0, 0),
            glucose_mg_dl=102.0,
            actor_user_id=pat.user_account_id,
        )
        db.commit()

    headers = _csrf_headers(doctor.client)
    cpf = _make_cpf("529982247")

    original_commit = OrmSession.commit
    original_rollback = OrmSession.rollback
    rollback_calls = 0

    def failing_commit(self):
        if any(
            isinstance(obj, ProvenanceEvent) and obj.activity_type == FHIR_EXPORT_ACTIVITY_TYPE
            for obj in self.new
        ):
            raise RuntimeError("simulated audit commit failure")
        return original_commit(self)

    def spy_rollback(self):
        nonlocal rollback_calls
        rollback_calls += 1
        return original_rollback(self)

    monkeypatch.setattr(OrmSession, "commit", failing_commit)
    monkeypatch.setattr(OrmSession, "rollback", spy_rollback)

    with TestClient(
        world.app,
        base_url=str(doctor.client.base_url),
        cookies=dict(doctor.client.cookies),
        raise_server_exceptions=False,
    ) as raw_client:
        resp = raw_client.post(
            f"/api/patients/{patient.id}/report.fhir.json",
            headers=headers,
            json={
                "start_date": "2026-12-11",
                "end_date": "2026-12-11",
                "identifier_type": "cpf",
                "identifier_value": cpf,
                "confirmed": True,
            },
        )

    assert resp.status_code == 500
    assert "application/fhir+json" not in resp.headers.get("content-type", "")
    assert "content-disposition" not in {k.lower() for k in resp.headers.keys()}
    assert rollback_calls >= 1

    with SessionLocal() as db:
        assert (
            db.query(ProvenanceEvent)
            .filter(
                ProvenanceEvent.activity_type == FHIR_EXPORT_ACTIVITY_TYPE,
                ProvenanceEvent.entity_id == patient.id,
            )
            .count()
            == 0
        )


def test_fhir_byte_cap_3mib_returns_413_and_missing_source_returns_422(world, monkeypatch):
    from app.services import fhir_export_query

    reset_rate_limit()
    patient = world.patient()
    doctor = world.doctor()
    _link_active(world, patient.id, doctor.id)

    with SessionLocal() as db:
        pat = db.get(Patient, patient.id)
        create_manual_glucose_record(
            db,
            patient=pat,
            measured_at=datetime(2026, 12, 10, 10, 0, 0),
            glucose_mg_dl=112.0,
            actor_user_id=pat.user_account_id,
        )
        sourceless = GlucoseRecord(
            patient_id=patient.id,
            measured_at=datetime(2026, 12, 12, 10, 0, 0),
            glucose_mg_dl=128.0,
        )
        db.add(sourceless)
        db.commit()

    headers = _csrf_headers(doctor.client)
    cpf = _make_cpf("529982247")

    # Reading without any GlucoseRecordSource -> explicit 422 fhir_inconsistent_reading_origin
    resp_sourceless = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-12",
            "end_date": "2026-12-12",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp_sourceless.status_code == 422
    assert resp_sourceless.json()["detail"] == "fhir_inconsistent_reading_origin"

    # Serialized payload exceeding 3 MiB -> 413 fhir_export_too_large and no audit row
    monkeypatch.setattr(
        fhir_export_query,
        "serialize_fhir_bundle",
        lambda _bundle: b"x" * (fhir_export_query.FHIR_EXPORT_MAX_BYTES + 1),
    )
    resp_413 = doctor.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp_413.status_code == 413
    assert resp_413.json()["detail"] == "fhir_export_too_large"

    with SessionLocal() as db:
        assert (
            db.query(ProvenanceEvent)
            .filter(
                ProvenanceEvent.activity_type == FHIR_EXPORT_ACTIVITY_TYPE,
                ProvenanceEvent.entity_id == patient.id,
            )
            .count()
            == 0
        )



def test_fhir_patient_self_export_cpf_cns_isolation_and_audit(world):
    reset_rate_limit()
    patient_a = world.patient()
    patient_b = world.patient()

    with SessionLocal() as db:
        pat_a = db.get(Patient, patient_a.id)
        pat_b = db.get(Patient, patient_b.id)
        create_manual_glucose_record(
            db,
            patient=pat_a,
            measured_at=datetime(2026, 12, 10, 10, 15, 0),
            glucose_mg_dl=114.0,
            context_label="pre_breakfast",
            notes="Patient A private note",
            actor_user_id=pat_a.user_account_id,
        )
        create_manual_glucose_record(
            db,
            patient=pat_b,
            measured_at=datetime(2026, 12, 10, 11, 30, 0),
            glucose_mg_dl=245.0,
            context_label="post_lunch",
            notes="Patient B private note",
            actor_user_id=pat_b.user_account_id,
        )

    cpf = _make_cpf("529982247")
    cns = _make_cns_cadsus("70000000000002")
    headers = _csrf_headers(patient_a.client)

    # Patient A exports own data with CPF
    resp_cpf = patient_a.client.post(
        f"/api/patients/{patient_a.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp_cpf.status_code == 200
    assert resp_cpf.headers["content-type"].startswith("application/fhir+json")
    assert "no-store" in resp_cpf.headers["cache-control"]
    assert resp_cpf.headers["x-content-type-options"] == "nosniff"
    bundle_cpf = resp_cpf.json()
    assert bundle_cpf["entry"][0]["resource"]["id"] == patient_a.id
    assert bundle_cpf["entry"][0]["resource"]["identifier"][0]["system"] == CPF_SYSTEM
    assert bundle_cpf["entry"][0]["resource"]["identifier"][0]["value"] == cpf
    assert bundle_cpf["entry"][1]["resource"]["valueQuantity"]["value"] == 114.0
    assert "Patient A private note" not in resp_cpf.text
    assert "Patient B" not in resp_cpf.text

    # Patient A exports own data with CNS (official)
    resp_cns = patient_a.client.post(
        f"/api/patients/{patient_a.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cns",
            "identifier_value": cns,
            "cns_use": "official",
            "confirmed": True,
        },
    )
    assert resp_cns.status_code == 200
    bundle_cns = resp_cns.json()
    assert bundle_cns["entry"][0]["resource"]["identifier"][0]["system"] == CNS_SYSTEM
    assert bundle_cns["entry"][0]["resource"]["identifier"][0]["use"] == "official"
    assert bundle_cns["entry"][0]["resource"]["identifier"][0]["value"] == cns

    # Session overrides URL patient_id: posting to patient_b.id still exports ONLY patient_a's data
    resp_override = patient_a.client.post(
        f"/api/patients/{patient_b.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    )
    assert resp_override.status_code == 200
    bundle_override = resp_override.json()
    assert bundle_override["entry"][0]["resource"]["id"] == patient_a.id
    assert bundle_override["entry"][1]["resource"]["valueQuantity"]["value"] == 114.0
    assert "245" not in resp_override.text

    # Audit recorded as self-export by patient without link_id and without CPF/CNS numbers
    with SessionLocal() as db:
        events_a = (
            db.query(ProvenanceEvent)
            .filter(
                ProvenanceEvent.activity_type == FHIR_EXPORT_ACTIVITY_TYPE,
                ProvenanceEvent.entity_id == patient_a.id,
            )
            .all()
        )
        events_b = (
            db.query(ProvenanceEvent)
            .filter(
                ProvenanceEvent.activity_type == FHIR_EXPORT_ACTIVITY_TYPE,
                ProvenanceEvent.entity_id == patient_b.id,
            )
            .all()
        )
        assert len(events_a) == 3
        assert len(events_b) == 0
        for ev in events_a:
            meta = ev.metadata_json
            meta_str = json.dumps(meta)
            assert cpf not in meta_str
            assert cns not in meta_str
            assert meta["actor_role"] == "patient"
            assert meta["link_id"] is None
            assert meta["identifier_included"] is True
            assert meta["identifier_type"] in {"cpf", "cns"}
            assert meta["eligible_count"] == 1
            assert meta["start_date"] == "2026-12-10"
            assert meta["end_date"] == "2026-12-10"


def test_fhir_patient_validation_and_assistant_token_rejected(world):
    reset_rate_limit()
    from app.services.integration import SCOPES, create_token

    patient = world.patient()
    with SessionLocal() as db:
        pat = db.get(Patient, patient.id)
        create_manual_glucose_record(
            db,
            patient=pat,
            measured_at=datetime(2026, 12, 10, 10, 0, 0),
            glucose_mg_dl=108.0,
            actor_user_id=pat.user_account_id,
        )
        _, raw_assistant_token = create_token(
            db,
            account=pat.user_account,
            patient=pat,
            name="whatsapp-assistant",
            scopes=list(SCOPES),
            expires_in_days=30,
            client_request_id="req-fhir-patient-token-test",
        )
        db.commit()

    headers = _csrf_headers(patient.client)
    cpf = _make_cpf("529982247")

    # Missing identifier -> 422
    resp_missing = patient.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": "",
            "confirmed": True,
        },
    )
    assert resp_missing.status_code == 422

    # Invalid identifier -> 422 without echoing
    bad_cpf = "98765432101"
    resp_invalid = patient.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": bad_cpf,
            "confirmed": True,
        },
    )
    assert resp_invalid.status_code == 422
    assert bad_cpf not in resp_invalid.text

    # Missing confirmation -> 422
    resp_unconfirmed = patient.client.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers=headers,
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": False,
        },
    )
    assert resp_unconfirmed.status_code == 422
    assert resp_unconfirmed.json()["detail"] == "fhir_confirmation_required"

    # Assistant/WhatsApp integration token must NOT gain access
    anon = world.new_client()
    assert anon.get(
        "/api/patients/fhir-export/csrf",
        headers={"Authorization": f"Bearer {raw_assistant_token}"},
    ).status_code == 401
    assert anon.post(
        f"/api/patients/{patient.id}/report.fhir.json",
        headers={
            "Authorization": f"Bearer {raw_assistant_token}",
            "Origin": "https://testserver",
        },
        json={
            "start_date": "2026-12-10",
            "end_date": "2026-12-10",
            "identifier_type": "cpf",
            "identifier_value": cpf,
            "confirmed": True,
        },
    ).status_code == 401
