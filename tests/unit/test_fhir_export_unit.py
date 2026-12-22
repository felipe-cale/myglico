from __future__ import annotations

from datetime import datetime, timezone
import json

import pytest

from app.services.fhir_export import (
    BR_CORE_OBSERVATION_PROFILE,
    BR_CORE_PATIENT_PROFILE,
    FHIR_CONTRACT_VERSION,
    FhirExportInconsistencyError,
    FhirExportInput,
    FhirExportPatient,
    FhirExportReading,
    FhirExportSource,
    build_fhir_bundle,
    serialize_fhir_bundle,
)
from app.services.fhir_identifiers import (
    CNS_SYSTEM,
    CPF_SYSTEM,
    IdentifierValidationError,
    build_fhir_patient_identifier,
    validate_cns,
    validate_cpf,
)


def _make_cpf(nine_digits: str) -> str:
    d1 = (sum(int(nine_digits[i]) * (10 - i) for i in range(9)) * 10) % 11
    if d1 == 10:
        d1 = 0
    ten = nine_digits + str(d1)
    d2 = (sum(int(ten[i]) * (11 - i) for i in range(10)) * 10) % 11
    if d2 == 10:
        d2 = 0
    return ten + str(d2)


def _make_cns_pis(eleven_digits: str) -> str:
    assert eleven_digits[0] in {"1", "2"}
    total = sum(int(eleven_digits[i]) * (15 - i) for i in range(11))
    dv = 11 - (total % 11)
    if dv == 11:
        dv = 0
    if dv == 10:
        total += 2
        dv = 11 - (total % 11)
        return f"{eleven_digits}001{dv}"
    return f"{eleven_digits}000{dv}"


def _make_cns_cadsus(fourteen_digits: str) -> str:
    assert fourteen_digits[0] in {"7", "8", "9"}
    partial = sum(int(fourteen_digits[i]) * (15 - i) for i in range(14))
    dv = (11 - (partial % 11)) % 11
    assert dv != 10
    return f"{fourteen_digits}{dv}"


def _validate_bundle_structure(bundle: dict) -> list[str]:
    """Structural R4 + BR Core invariant checker (offline complement to HL7 validator)."""
    errors: list[str] = []
    if bundle.get("resourceType") != "Bundle":
        errors.append("bundle-type-missing")
    if bundle.get("type") != "collection":
        errors.append("bundle-not-collection")
    if "total" in bundle:
        errors.append("bundle-total-not-allowed-for-collection")

    entries = bundle.get("entry") or []
    full_urls = set()
    for entry in entries:
        if "request" in entry:
            errors.append("bundle-entry-request-not-allowed")
        full_url = entry.get("fullUrl", "")
        if not full_url.startswith("urn:uuid:"):
            errors.append(f"invalid-fullUrl:{full_url}")
        if full_url in full_urls:
            errors.append(f"duplicate-fullUrl:{full_url}")
        full_urls.add(full_url)

    patients = [e["resource"] for e in entries if e["resource"].get("resourceType") == "Patient"]
    if len(patients) != 1:
        errors.append("expected-single-patient")
    else:
        pat = patients[0]
        if not pat.get("gender"):
            errors.append("br-core-pat-gender-required")
        if not pat.get("name") or not any(n.get("text") or n.get("family") or n.get("given") for n in pat["name"]):
            errors.append("br-core-pat-1")
        idents = pat.get("identifier") or []
        has_cpf_or_cns = any(i.get("system") in {CPF_SYSTEM, CNS_SYSTEM} and i.get("value") for i in idents)
        if not has_cpf_or_cns:
            errors.append("br-core-pat-2")
        for ident in idents:
            if ident.get("system") == CNS_SYSTEM and ident.get("use") not in {"official", "temp"}:
                errors.append("br-core-pat-3")

    for entry in entries:
        res = entry["resource"]
        rtype = res.get("resourceType")
        if rtype == "Observation":
            ref = (res.get("subject") or {}).get("reference")
            if ref not in full_urls:
                errors.append(f"unresolvable-subject:{ref}")
            if "note" in res:
                errors.append("unexpected-observation-note")
        elif rtype == "Provenance":
            for target in res.get("target") or []:
                if target.get("reference") not in full_urls:
                    errors.append(f"unresolvable-target:{target.get('reference')}")

    return errors


def test_cpf_validation_accepts_masked_and_leading_zeros_and_rejects_invalid():
    cpf_zero = _make_cpf("012345678")
    assert cpf_zero.startswith("0")
    masked = f"{cpf_zero[:3]}.{cpf_zero[3:6]}.{cpf_zero[6:9]}-{cpf_zero[9:]}"
    assert validate_cpf(masked) == cpf_zero
    assert validate_cpf(f"  {cpf_zero}  ") == cpf_zero

    for bad in ("11111111111", "00000000000", "1234567890", cpf_zero[:-1] + "9", "abc", ""):
        with pytest.raises(IdentifierValidationError) as exc:
            validate_cpf(bad)
        assert bad not in str(exc.value) or bad == ""


def test_cns_validation_covers_pis_000_001_and_cadsus():
    cns_pis_000 = _make_cns_pis("12345678901")
    assert cns_pis_000[11:14] == "000"
    assert validate_cns(cns_pis_000) == cns_pis_000

    # Find an 11-digit PIS starting with 2 that triggers the dv == 10 -> 001 rule.
    pis_rest1_base = next(
        f"200000000{n:02d}"
        for n in range(100)
        if 11 - (sum(int(f"200000000{n:02d}"[i]) * (15 - i) for i in range(11)) % 11) == 10
    )
    cns_pis_001 = _make_cns_pis(pis_rest1_base)
    assert cns_pis_001[11:14] == "001"
    assert validate_cns(cns_pis_001) == cns_pis_001

    cns_cadsus = _make_cns_cadsus("70000000000002")
    assert validate_cns(f"{cns_cadsus[:3]} {cns_cadsus[3:7]} {cns_cadsus[7:11]} {cns_cadsus[11:]}") == cns_cadsus

    for bad in ("300000000000000", "700000000000000", "12345", "777777777777777"):
        with pytest.raises(IdentifierValidationError):
            validate_cns(bad)


def test_identifier_encoding_rejects_cns_use_for_cpf_and_requires_it_for_cns():
    cpf = _make_cpf("529982247")
    with pytest.raises(IdentifierValidationError):
        build_fhir_patient_identifier("cpf", cpf, cns_use="official")

    cns = _make_cns_cadsus("70000000000002")
    with pytest.raises(IdentifierValidationError):
        build_fhir_patient_identifier("cns", cns, cns_use=None)

    ident_cns = build_fhir_patient_identifier("cns", cns, cns_use="temp")
    assert ident_cns["system"] == CNS_SYSTEM
    assert ident_cns["use"] == "temp"
    assert ident_cns["type"]["coding"][0]["code"] == "HC"


def test_bundle_serializer_loinc_evidence_context_provenance_and_negative_br_core_pat_2():
    cpf = _make_cpf("529982247")
    patient = FhirExportPatient(
        id="11111111-1111-4111-8111-111111111111",
        name="Maria Silva",
        timezone="America/Sao_Paulo",
        user_id="22222222-2222-4222-8222-222222222222",
    )
    r1 = FhirExportReading(
        id="33333333-3333-4333-8333-333333333331",
        measured_at=datetime(2026, 12, 21, 12, 0, 0),
        created_at=datetime(2026, 12, 21, 12, 5, 0),
        glucose_mg_dl=112.0,
        context_label="pre_breakfast",
        sources=(
            FhirExportSource(
                id="44444444-4444-4444-8444-444444444441",
                source_type="glico_photo",
                actor_user_id=patient.user_id,
                device_id=None,
                entered_at=datetime(2026, 12, 21, 12, 5, 0),
                event_id="55555555-5555-4555-8555-555555555551",
                event_occurred_at=datetime(2026, 12, 21, 12, 5, 0),
            ),
        ),
    )
    r2 = FhirExportReading(
        id="33333333-3333-4333-8333-333333333332",
        measured_at=datetime(2026, 12, 21, 15, 0, 0),
        created_at=datetime(2026, 12, 21, 15, 1, 0),
        glucose_mg_dl=148.5,
        context_label="unspecified",
        sources=(
            FhirExportSource(
                id="44444444-4444-4444-8444-444444444442",
                source_type="integration_manual",
                actor_user_id=None,
                device_id=None,
                entered_at=datetime(2026, 12, 21, 15, 1, 0),
                metadata_json={"measurement_method": "glucometer"},
            ),
        ),
    )

    bundle = build_fhir_bundle(
        FhirExportInput(
            patient=patient,
            identifier_type="cpf",
            identifier_value=cpf,
            cns_use=None,
            readings=(r2, r1),
            export_id="66666666-6666-4666-8666-666666666666",
            exported_at=datetime(2026, 12, 21, 18, 0, 0, tzinfo=timezone.utc),
        )
    )
    raw_bytes = serialize_fhir_bundle(bundle)
    parsed = json.loads(raw_bytes.decode("utf-8"))

    assert _validate_bundle_structure(parsed) == []
    assert parsed["entry"][0]["resource"]["resourceType"] == "Patient"
    assert parsed["entry"][0]["resource"]["meta"]["profile"] == [BR_CORE_PATIENT_PROFILE]
    obs1 = parsed["entry"][1]["resource"]
    obs2 = parsed["entry"][2]["resource"]
    assert obs1["meta"]["profile"] == [BR_CORE_OBSERVATION_PROFILE]
    assert obs2["meta"]["profile"] == [BR_CORE_OBSERVATION_PROFILE]
    assert "meta" not in parsed["entry"][3]["resource"]
    # Sorted by measured_at: r1 first, r2 second.
    assert obs1["id"] == r1.id
    assert obs2["id"] == r2.id
    # Channel glico_photo does NOT imply glucometer -> 32016-8 capillary.
    assert obs1["code"]["coding"][0]["code"] == "32016-8"
    assert obs1["effectiveDateTime"].endswith("-03:00")
    assert obs1["component"][0]["valueCodeableConcept"]["coding"][0]["code"] == "pre_breakfast"
    # Explicit glucometer evidence -> 41653-7; unspecified context omitted.
    assert obs2["code"]["coding"][0]["code"] == "41653-7"
    assert "component" not in obs2
    assert "category" not in obs1

    # Negative BR Core test (br-core-pat-2): removing CPF/CNS fails validation.
    broken = json.loads(raw_bytes.decode("utf-8"))
    broken["entry"][0]["resource"]["identifier"] = []
    assert "br-core-pat-2" in _validate_bundle_structure(broken)
    assert FHIR_CONTRACT_VERSION == "1.0.0"


def test_serializer_rejects_dataset_source_and_unknown_context():
    cpf = _make_cpf("529982247")
    patient = FhirExportPatient(
        id="11111111-1111-4111-8111-111111111111",
        name="Maria Silva",
        timezone="America/Sao_Paulo",
        user_id="22222222-2222-4222-8222-222222222222",
    )
    dataset_reading = FhirExportReading(
        id="33333333-3333-4333-8333-333333333331",
        measured_at=datetime(2026, 12, 21, 12, 0, 0),
        created_at=datetime(2026, 12, 21, 12, 5, 0),
        glucose_mg_dl=110.0,
        context_label=None,
        sources=(
            FhirExportSource(
                id="44444444-4444-4444-8444-444444444441",
                source_type="dataset",
                actor_user_id=None,
                device_id=None,
                entered_at=datetime(2026, 12, 21, 12, 5, 0),
            ),
        ),
    )
    with pytest.raises(FhirExportInconsistencyError):
        build_fhir_bundle(
            FhirExportInput(
                patient=patient,
                identifier_type="cpf",
                identifier_value=cpf,
                cns_use=None,
                readings=(dataset_reading,),
            )
        )

    bad_ctx_reading = FhirExportReading(
        id="33333333-3333-4333-8333-333333333332",
        measured_at=datetime(2026, 12, 21, 12, 0, 0),
        created_at=datetime(2026, 12, 21, 12, 5, 0),
        glucose_mg_dl=110.0,
        context_label="free_text_pii",
        sources=(
            FhirExportSource(
                id="44444444-4444-4444-8444-444444444442",
                source_type="manual",
                actor_user_id=patient.user_id,
                device_id=None,
                entered_at=datetime(2026, 12, 21, 12, 5, 0),
            ),
        ),
    )
    with pytest.raises(FhirExportInconsistencyError) as exc:
        build_fhir_bundle(
            FhirExportInput(
                patient=patient,
                identifier_type="cpf",
                identifier_value=cpf,
                cns_use=None,
                readings=(bad_ctx_reading,),
            )
        )
    assert exc.value.code == "fhir_inconsistent_reading_context"


def test_provenance_ids_are_unique_and_deterministic_when_sharing_fallback_event_id():
    cpf = _make_cpf("529982247")
    patient = FhirExportPatient(
        id="11111111-1111-4111-8111-111111111111",
        name="Maria Silva",
        timezone="America/Sao_Paulo",
        user_id="22222222-2222-4222-8222-222222222222",
    )
    shared_event_id = "55555555-5555-4555-8555-555555555599"
    reading = FhirExportReading(
        id="33333333-3333-4333-8333-333333333339",
        measured_at=datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc),
        created_at=datetime(2026, 12, 21, 12, 5, 0, tzinfo=timezone.utc),
        glucose_mg_dl=115.0,
        context_label=None,
        sources=(
            FhirExportSource(
                id="44444444-4444-4444-8444-444444444491",
                source_type="manual",
                actor_user_id=patient.user_id,
                device_id=None,
                entered_at=datetime(2026, 12, 21, 12, 5, 0, tzinfo=timezone.utc),
                event_id=shared_event_id,
            ),
            FhirExportSource(
                id="44444444-4444-4444-8444-444444444492",
                source_type="glico_text",
                actor_user_id=patient.user_id,
                device_id=None,
                entered_at=datetime(2026, 12, 21, 12, 6, 0, tzinfo=timezone.utc),
                event_id=shared_event_id,
            ),
        ),
    )
    export_input = FhirExportInput(
        patient=patient,
        identifier_type="cpf",
        identifier_value=cpf,
        cns_use=None,
        readings=(reading,),
        export_id="99999999-9999-4999-8999-999999999999",
        exported_at=datetime(2026, 12, 21, 13, 0, 0, tzinfo=timezone.utc),
    )
    bundle_a = build_fhir_bundle(export_input)
    bundle_b = build_fhir_bundle(export_input)
    assert _validate_bundle_structure(bundle_a) == []
    prov_a = [e for e in bundle_a["entry"] if e["resource"]["resourceType"] == "Provenance"]
    prov_b = [e for e in bundle_b["entry"] if e["resource"]["resourceType"] == "Provenance"]
    assert len(prov_a) == 2
    assert prov_a[0]["fullUrl"] != prov_a[1]["fullUrl"]
    assert prov_a[0]["resource"]["id"] != prov_a[1]["resource"]["id"]
    assert [p["fullUrl"] for p in prov_a] == [p["fullUrl"] for p in prov_b]
