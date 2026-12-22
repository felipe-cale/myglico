"""Pure deterministic FHIR R4 / BR Core Bundle serializer for clinical glucose exports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from app.core.patient_time import patient_local_datetime
from app.services.fhir_identifiers import build_fhir_patient_identifier

FHIR_CONTRACT_VERSION = "1.0.0"

BR_CORE_PATIENT_PROFILE = "https://br-core.saude.gov.br/fhir/StructureDefinition/br-core-patient"
BR_CORE_OBSERVATION_PROFILE = "https://br-core.saude.gov.br/fhir/StructureDefinition/br-core-observation"

LOINC_SYSTEM = "http://loinc.org"
LOINC_GLUCOSE_GLUCOMETER = ("41653-7", "Glucose [Mass/volume] in Blood by Glucometer")
LOINC_GLUCOSE_CAPILLARY = ("32016-8", "Glucose [Mass/volume] in Capillary blood")
LOINC_GLUCOSE_BLOOD = ("2339-0", "Glucose [Mass/volume] in Blood")

UCUM_SYSTEM = "http://unitsofmeasure.org"
MEAL_CONTEXT_COMPONENT_SYSTEM = "https://myglico.app/fhir/CodeSystem/meal-context-component"
MEAL_CONTEXT_VALUE_SYSTEM = "https://myglico.app/fhir/CodeSystem/meal-context"
PROVENANCE_ACTIVITY_SYSTEM = "https://myglico.app/fhir/CodeSystem/provenance-activity"
PROVENANCE_PARTICIPANT_SYSTEM = "http://terminology.hl7.org/CodeSystem/provenance-participant-type"
SOFTWARE_AGENT_SYSTEM = "https://myglico.app/fhir/sid/software-agent"
SOURCE_ENTITY_SYSTEM = "https://myglico.app/fhir/sid/glucose-record-source"

MEAL_CONTEXT_LABELS: dict[str, str] = {
    "pre_breakfast": "Before breakfast",
    "post_breakfast": "After breakfast",
    "pre_lunch": "Before lunch",
    "post_lunch": "After lunch",
    "pre_supper": "Before supper",
    "post_supper": "After supper",
    "pre_snack": "Before snack",
}

ELIGIBLE_SOURCE_ACTIVITIES: dict[str, tuple[str, str]] = {
    "manual": ("manual-entry", "Manual diary entry"),
    "glico_text": ("glico-text", "Glico text entry"),
    "glico_photo": ("glico-photo", "Glico photo entry"),
    "glico_audio": ("glico-audio", "Glico audio entry"),
    "integration": ("integration-entry", "External integration entry"),
    "integration_manual": ("integration-manual", "Integration manual entry"),
    "integration_text": ("integration-text", "Integration text entry"),
    "integration_photo": ("integration-photo", "Integration photo entry"),
    "integration_audio": ("integration-audio", "Integration audio entry"),
}

EXCLUDED_SOURCE_TYPES = {"dataset", "raw_import_record"}


class FhirExportInconsistencyError(ValueError):
    """Raised when clinical readings lack verifiable origin or context integrity."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class FhirExportPatient:
    id: str
    name: str
    timezone: str
    user_id: str | None = None


@dataclass(frozen=True)
class FhirExportSource:
    id: str
    source_type: str
    actor_user_id: str | None
    device_id: str | None
    entered_at: datetime
    transformation_rule: str | None = None
    metadata_json: dict[str, Any] | None = None
    event_id: str | None = None
    event_occurred_at: datetime | None = None


@dataclass(frozen=True)
class FhirExportReading:
    id: str
    measured_at: datetime
    created_at: datetime
    glucose_mg_dl: float
    context_label: str | None
    sources: tuple[FhirExportSource, ...]


@dataclass(frozen=True)
class FhirExportInput:
    patient: FhirExportPatient
    identifier_type: str
    identifier_value: str
    cns_use: str | None
    readings: tuple[FhirExportReading, ...]
    export_id: str | None = None
    exported_at: datetime | None = None
    include_br_core_profiles: bool = True


def _utc_iso_z(value: datetime) -> str:
    aware = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return aware.isoformat().replace("+00:00", "Z")


def _select_loinc_code(sources: tuple[FhirExportSource, ...]) -> tuple[str, str]:
    for source in sources:
        meta = source.metadata_json if isinstance(source.metadata_json, dict) else {}
        if meta.get("measurement_method") == "glucometer" or meta.get("device_type") == "glucometer":
            return LOINC_GLUCOSE_GLUCOMETER
    for source in sources:
        meta = source.metadata_json if isinstance(source.metadata_json, dict) else {}
        if meta.get("sample_type") == "blood_unspecified":
            return LOINC_GLUCOSE_BLOOD
    return LOINC_GLUCOSE_CAPILLARY


def _build_patient_resource(
    patient: FhirExportPatient,
    identifier_obj: dict[str, Any],
    *,
    include_br_core_profiles: bool,
) -> dict[str, Any]:
    if not patient.name or not patient.name.strip():
        raise FhirExportInconsistencyError("fhir_inconsistent_patient")
    resource: dict[str, Any] = {
        "resourceType": "Patient",
        "id": patient.id,
        "identifier": [identifier_obj],
        "name": [{"text": patient.name.strip()}],
        "gender": "unknown",
    }
    if include_br_core_profiles:
        resource["meta"] = {"profile": [BR_CORE_PATIENT_PROFILE]}
    return resource


def _build_observation_resource(
    reading: FhirExportReading,
    patient: FhirExportPatient,
    *,
    include_br_core_profiles: bool,
) -> dict[str, Any]:
    if not math.isfinite(reading.glucose_mg_dl) or reading.glucose_mg_dl <= 0:
        raise FhirExportInconsistencyError("fhir_inconsistent_reading_value")
    if not reading.sources:
        raise FhirExportInconsistencyError("fhir_inconsistent_reading_origin")

    loinc_code, loinc_display = _select_loinc_code(reading.sources)
    effective_dt = patient_local_datetime(reading.measured_at, patient.timezone).isoformat()

    resource: dict[str, Any] = {
        "resourceType": "Observation",
        "id": reading.id,
        "status": "final",
        "code": {
            "coding": [
                {
                    "system": LOINC_SYSTEM,
                    "code": loinc_code,
                    "display": loinc_display,
                }
            ]
        },
        "subject": {"reference": f"urn:uuid:{patient.id}"},
        "effectiveDateTime": effective_dt,
        "issued": _utc_iso_z(reading.created_at),
        "valueQuantity": {
            "value": reading.glucose_mg_dl,
            "unit": "mg/dL",
            "system": UCUM_SYSTEM,
            "code": "mg/dL",
        },
    }
    if include_br_core_profiles:
        resource["meta"] = {"profile": [BR_CORE_OBSERVATION_PROFILE]}

    if patient.user_id and any(src.actor_user_id == patient.user_id for src in reading.sources):
        resource["performer"] = [{"reference": f"urn:uuid:{patient.id}"}]

    raw_context = reading.context_label.strip() if isinstance(reading.context_label, str) else ""
    if raw_context and raw_context != "unspecified":
        display = MEAL_CONTEXT_LABELS.get(raw_context)
        if display is None:
            raise FhirExportInconsistencyError("fhir_inconsistent_reading_context")
        resource["component"] = [
            {
                "code": {
                    "coding": [
                        {
                            "system": MEAL_CONTEXT_COMPONENT_SYSTEM,
                            "code": "meal-context",
                            "display": "Meal context",
                        }
                    ]
                },
                "valueCodeableConcept": {
                    "coding": [
                        {
                            "system": MEAL_CONTEXT_VALUE_SYSTEM,
                            "code": raw_context,
                            "display": display,
                        }
                    ]
                },
            }
        ]

    return resource


def _build_provenance_resource(
    source: FhirExportSource,
    reading: FhirExportReading,
    patient: FhirExportPatient,
) -> dict[str, Any]:
    if source.source_type in EXCLUDED_SOURCE_TYPES:
        raise FhirExportInconsistencyError("fhir_ineligible_dataset_source")
    activity_info = ELIGIBLE_SOURCE_ACTIVITIES.get(source.source_type)
    if activity_info is None:
        raise FhirExportInconsistencyError("fhir_inconsistent_reading_origin")
    activity_code, activity_display = activity_info

    if patient.user_id and source.actor_user_id == patient.user_id:
        agent = {
            "type": {"coding": [{"system": PROVENANCE_PARTICIPANT_SYSTEM, "code": "author"}]},
            "who": {"reference": f"urn:uuid:{patient.id}"},
        }
    elif source.source_type.startswith("glico_") or source.source_type.startswith("integration"):
        agent = {
            "type": {"coding": [{"system": PROVENANCE_PARTICIPANT_SYSTEM, "code": "assembler"}]},
            "who": {"identifier": {"system": SOFTWARE_AGENT_SYSTEM, "value": "myglico-ingestion"}},
        }
    else:
        raise FhirExportInconsistencyError("fhir_inconsistent_reading_origin")

    provenance_id = str(
        uuid5(
            NAMESPACE_URL,
            f"https://myglico.app/fhir/Provenance/{source.id}:{source.event_id or ''}",
        )
    )
    recorded_at = _utc_iso_z(source.event_occurred_at or source.entered_at)

    return {
        "resourceType": "Provenance",
        "id": provenance_id,
        "target": [{"reference": f"urn:uuid:{reading.id}"}],
        "recorded": recorded_at,
        "activity": {
            "coding": [
                {
                    "system": PROVENANCE_ACTIVITY_SYSTEM,
                    "code": activity_code,
                    "display": activity_display,
                }
            ]
        },
        "agent": [agent],
        "entity": [
            {
                "role": "source",
                "what": {"identifier": {"system": SOURCE_ENTITY_SYSTEM, "value": source.id}},
            }
        ],
    }


def build_fhir_bundle(data: FhirExportInput) -> dict[str, Any]:
    """Build a deterministic FHIR R4 Bundle (collection) from pre-validated inputs."""
    identifier_obj = build_fhir_patient_identifier(
        data.identifier_type,
        data.identifier_value,
        cns_use=data.cns_use,
    )
    export_id = data.export_id or str(uuid4())
    exported_at = _utc_iso_z(data.exported_at or datetime.now(timezone.utc))

    patient_resource = _build_patient_resource(
        data.patient,
        identifier_obj,
        include_br_core_profiles=data.include_br_core_profiles,
    )
    entries: list[dict[str, Any]] = [
        {"fullUrl": f"urn:uuid:{patient_resource['id']}", "resource": patient_resource}
    ]

    ordered_readings = sorted(data.readings, key=lambda r: (r.measured_at, r.id))
    provenance_entries: list[dict[str, Any]] = []

    for reading in ordered_readings:
        observation = _build_observation_resource(
            reading,
            data.patient,
            include_br_core_profiles=data.include_br_core_profiles,
        )
        entries.append({"fullUrl": f"urn:uuid:{observation['id']}", "resource": observation})

        ordered_sources = sorted(reading.sources, key=lambda s: (s.entered_at, s.id))
        for source in ordered_sources:
            provenance = _build_provenance_resource(source, reading, data.patient)
            provenance_entries.append(
                {"fullUrl": f"urn:uuid:{provenance['id']}", "resource": provenance}
            )

    entries.extend(provenance_entries)

    return {
        "resourceType": "Bundle",
        "id": export_id,
        "type": "collection",
        "timestamp": exported_at,
        "entry": entries,
    }


def serialize_fhir_bundle(bundle: dict[str, Any]) -> bytes:
    """Serialize a FHIR Bundle into strict UTF-8 JSON bytes (no NaN/Infinity)."""
    return json.dumps(bundle, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
