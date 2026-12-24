"""Scoped database queries and audit logging for clinical FHIR exports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.patient_time import local_range_utc_bounds
from app.models.entities import (
    GlucoseRecord,
    Patient,
    PatientDoctorLink,
    ProvenanceEvent,
)
from app.services.fhir_export import (
    FHIR_CONTRACT_VERSION,
    FhirExportInput,
    FhirExportPatient,
    FhirExportReading,
    FhirExportSource,
    build_fhir_bundle,
    serialize_fhir_bundle,
)

FHIR_EXPORT_MAX_DAYS = 366
FHIR_EXPORT_MAX_BYTES = 3 * 1024 * 1024  # 3 MiB
FHIR_EXPORT_ACTIVITY_TYPE = "PatientFhirExported"

_CLINICAL_EVENT_ACTIVITIES = {
    "manual_glucose_entry",
    "glico_glucose_entry",
    "integration_glucose_entry",
}


@dataclass(frozen=True)
class FhirExportExecutionResult:
    payload_bytes: bytes
    filename: str
    export_id: str
    eligible_count: int
    excluded_dataset_count: int


def _is_dataset_or_uci_source(source) -> bool:
    return (
        source.source_type in {"dataset", "raw_import_record"}
        or source.raw_import_record_id is not None
        or source.import_batch_id is not None
    )


def execute_patient_fhir_export(
    db: Session,
    *,
    patient_id: str,
    doctor_id: str | None,
    actor_user_id: str,
    start_date: date,
    end_date: date,
    identifier_type: Literal["cpf", "cns"],
    identifier_value: str,
    cns_use: Literal["official", "temp"] | None,
) -> FhirExportExecutionResult:
    """Validate access, query eligible readings without N+1, serialize, and audit."""
    if start_date > end_date:
        raise HTTPException(status_code=400, detail="fhir_invalid_period")
    if (end_date - start_date).days + 1 > FHIR_EXPORT_MAX_DAYS:
        raise HTTPException(status_code=413, detail="fhir_export_too_large")

    link: PatientDoctorLink | None = None
    if doctor_id is not None:
        link = db.scalar(
            select(PatientDoctorLink).where(
                PatientDoctorLink.patient_id == patient_id,
                PatientDoctorLink.doctor_id == doctor_id,
                PatientDoctorLink.status == "ACTIVE",
            )
        )
    patient = db.scalar(
        select(Patient)
        .options(selectinload(Patient.user_account))
        .where(Patient.id == patient_id)
    )
    if patient is None or (doctor_id is not None and link is None):
        raise HTTPException(status_code=404, detail="Patient not found.")

    if patient.user_account is None:
        raise HTTPException(status_code=422, detail="fhir_inconsistent_patient")

    start_utc, end_utc = local_range_utc_bounds(start_date, end_date, patient.timezone)
    records = db.scalars(
        select(GlucoseRecord)
        .options(selectinload(GlucoseRecord.sources))
        .where(
            GlucoseRecord.patient_id == patient.id,
            GlucoseRecord.measured_at >= start_utc,
            GlucoseRecord.measured_at < end_utc,
        )
        .order_by(GlucoseRecord.measured_at.asc(), GlucoseRecord.id.asc())
    ).all()

    record_ids = [record.id for record in records]
    events_by_record_source: dict[tuple[str, str | None], ProvenanceEvent] = {}
    if record_ids:
        events = db.scalars(
            select(ProvenanceEvent)
            .where(
                ProvenanceEvent.entity_type == "glucose_record",
                ProvenanceEvent.entity_id.in_(record_ids),
                ProvenanceEvent.activity_type.in_(_CLINICAL_EVENT_ACTIVITIES),
            )
            .order_by(ProvenanceEvent.occurred_at.asc(), ProvenanceEvent.id.asc())
        ).all()
        for ev in events:
            events_by_record_source.setdefault((ev.entity_id, ev.source_id), ev)

    eligible_readings: list[FhirExportReading] = []
    excluded_dataset_count = 0

    for record in records:
        if record.sources and any(_is_dataset_or_uci_source(src) for src in record.sources):
            excluded_dataset_count += 1
            continue

        mapped_sources: list[FhirExportSource] = []
        for src in record.sources:
            ev = events_by_record_source.get((record.id, src.id)) or events_by_record_source.get((record.id, None))
            mapped_sources.append(
                FhirExportSource(
                    id=src.id,
                    source_type=src.source_type,
                    actor_user_id=src.actor_user_id,
                    device_id=src.device_id,
                    entered_at=src.entered_at,
                    transformation_rule=src.transformation_rule,
                    metadata_json=src.metadata_json,
                    event_id=ev.id if ev is not None else None,
                    event_occurred_at=ev.occurred_at if ev is not None else None,
                )
            )

        eligible_readings.append(
            FhirExportReading(
                id=record.id,
                measured_at=record.measured_at,
                created_at=record.created_at,
                glucose_mg_dl=record.glucose_mg_dl,
                context_label=record.context_label,
                sources=tuple(mapped_sources),
            )
        )

    if not eligible_readings:
        raise HTTPException(status_code=422, detail="fhir_no_eligible_readings")

    export_id = str(uuid4())
    exported_at = datetime.now(timezone.utc)
    bundle = build_fhir_bundle(
        FhirExportInput(
            patient=FhirExportPatient(
                id=patient.id,
                name=patient.name,
                timezone=patient.timezone,
                user_id=patient.user_account_id,
            ),
            identifier_type=identifier_type,
            identifier_value=identifier_value,
            cns_use=cns_use,
            readings=tuple(eligible_readings),
            export_id=export_id,
            exported_at=exported_at,
            include_br_core_profiles=True,
        )
    )
    payload_bytes = serialize_fhir_bundle(bundle)
    if len(payload_bytes) > FHIR_EXPORT_MAX_BYTES:
        raise HTTPException(status_code=413, detail="fhir_export_too_large")

    if link is not None:
        # Re-verify ACTIVE link right before committing the audit event.
        active_link_id = db.scalar(
            select(PatientDoctorLink.id).where(
                PatientDoctorLink.id == link.id,
                PatientDoctorLink.status == "ACTIVE",
            )
        )
        if active_link_id is None:
            raise HTTPException(status_code=404, detail="Patient not found.")

    audit_event = ProvenanceEvent(
        activity_type=FHIR_EXPORT_ACTIVITY_TYPE,
        entity_type="patient",
        entity_id=patient.id,
        actor_user_id=actor_user_id,
        source_type="user",
        source_id=actor_user_id,
        occurred_at=exported_at.replace(tzinfo=None),
        metadata_json={
            "actor_role": "doctor" if link is not None else "patient",
            "link_id": link.id if link is not None else None,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "eligible_count": len(eligible_readings),
            "excluded_dataset_count": excluded_dataset_count,
            "format": "application/fhir+json",
            "contract_version": FHIR_CONTRACT_VERSION,
            "confirmation": True,
            "identifier_included": True,
            "identifier_type": identifier_type,
            "export_id": export_id,
        },
    )
    db.add(audit_event)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    filename = f"myglico-fhir-{start_date.isoformat()}-{end_date.isoformat()}.json"
    return FhirExportExecutionResult(
        payload_bytes=payload_bytes,
        filename=filename,
        export_id=export_id,
        eligible_count=len(eligible_readings),
        excluded_dataset_count=excluded_dataset_count,
    )
