# Clinical FHIR R4 / BR Core Export Contract

This document defines the internal clinical export endpoint, transient identifier handling, FHIR R4 / BR Core 1.7.1 mapping, known omissions, and offline validation status for MyGlico.

## 1. Endpoint and Security Contract

- **CSRF token:** `GET /api/patients/fhir-export/csrf` (web session required, doctor role only).
- **Export:** `POST /api/patients/{patient_id}/report.fhir.json`
  - **Authentication:** Web session cookie (`require_session`). Bearer/MCP tokens are not accepted.
  - **Authorization:** Doctor role (`principal.doctor`) with an `ACTIVE` `PatientDoctorLink` for `patient_id` re-verified on every request. Patient accounts receive `403` even for their own records. Absent or unlinked patients return an indistinguishable `404`.
  - **Demo / inactive accounts:** No longer blocked for being demo or inactive; patients without a linked `user_account` still fail with `422` (`fhir_inconsistent_patient`). All other authorization and integrity checks remain enforced.
  - **Origin & CSRF:** Enforces same-origin (`Origin` / `Referer` via `is_same_origin`) and `X-MyGlico-CSRF` HMAC validation (`require_csrf`).
    - **Known limitation (proxy/Host dependency):** `is_same_origin` derives the expected origin from `request.base_url` (which relies on the `Host` header and, when `trust_forwarded_proto` is enabled, `X-Forwarded-Proto`) because there is no separate configured origin allowlist in `app/core/config.py`. Production deployments must ensure the reverse proxy / Vercel edge normalizes and overwrites `Host` and `X-Forwarded-Proto` before forwarding to FastAPI.
  - **Rate limiting:** `fhir_export` bucket (10 requests / 60s per doctor account and IP); identifiers are never included in rate-limit keys.
  - **Request body (`FhirReportExportPayload`, `extra="forbid"`):**
    - `start_date`, `end_date`: ISO `YYYY-MM-DD`, inclusive in the patient's timezone (`local_range_utc_bounds`), `start_date <= end_date`, max 366 days.
    - `identifier_type`: `"cpf"` or `"cns"`.
    - `identifier_value`: `SecretStr` (1–64 chars).
    - `cns_use`: `"official"` | `"temp"` (required for `"cns"`, rejected for `"cpf"`).
    - `confirmed`: must be `true`.
  - **Response:** `200 OK`, `Content-Type: application/fhir+json`, `Content-Disposition: attachment; filename="myglico-fhir-YYYY-MM-DD-YYYY-MM-DD.json"`, `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`. Maximum payload size is 3 MiB (`413 fhir_export_too_large` above limit, never truncated).
  - **Sanitized errors:** All `400`/`413`/`422` errors return generic machine-readable codes and never echo `identifier_value` or raw request bodies.

## 2. Transient Identifier Validation (CPF & CNS)

Identifiers are normalized by stripping spaces, dots, and hyphens while preserving leading zeros, and are **never** persisted, logged, audited, or cached:

- **CPF (`https://saude.gov.br/fhir/sid/cpf`):** 11 digits, non-repeated, standard two-digit mod-11 check digits. Encoded with `use="official"` and `type` `http://terminology.hl7.org/CodeSystem/v2-0203#TAX`.
- **CNS (`https://saude.gov.br/fhir/sid/cns`):** 15 digits, non-repeated, validated with official MS/DATASUS rules:
  - Leading digits `1` or `2` (PIS/PASEP-based): weighted sum of first 11 digits (weights `15..5`) mod 11, applying the `000` / `001` (`dv == 10` adds 2 to sum) suffix rule.
  - Leading digits `7`, `8`, or `9` (CadSUS national): weighted sum of all 15 digits (weights `15..1`) mod 11 == `0`.
  - Encoded with `use` `"official"` or `"temp"` as explicitly selected by the doctor (`br-core-pat-3`), and `type` `http://terminology.hl7.org/CodeSystem/v2-0203#HC`.

## 3. FHIR R4 Mapping

| Resource | Rules |
|---|---|
| `Bundle` | `type="collection"`, UUID `id`, UTC `timestamp`, `fullUrl="urn:uuid:<id>"`, strict UTF-8 JSON (`allow_nan=False`), no `request` or `total`. |
| `Patient` | `id=Patient.id`, `meta.profile=["https://br-core.saude.gov.br/fhir/StructureDefinition/br-core-patient"]`, `name[0].text` (integral decrypted name), `gender="unknown"` (not stored in MyGlico), `identifier[0]` (CPF or CNS only). |
| `Observation` | One per eligible `GlucoseRecord`, ordered by `(measured_at, id)`. `meta.profile=["https://br-core.saude.gov.br/fhir/StructureDefinition/br-core-observation"]`, `status="final"`, `subject` -> `urn:uuid:<Patient.id>`, `effectiveDateTime` in patient timezone with offset, `issued` (`created_at` UTC `Z`), `valueQuantity` in UCUM `mg/dL`. |
| `Provenance` | Base FHIR R4 resource (no BR Core profile declared). One per eligible `GlucoseRecordSource`, deterministic UUIDv5 `id` from `(source.id, event_id)`, `target` -> `urn:uuid:<Observation.id>`, `recorded` UTC `Z`, `activity` (`https://myglico.app/fhir/CodeSystem/provenance-activity`), `agent.who` (Patient when `actor_user_id == patient.user_account_id`, software-agent `myglico-ingestion` for Glico/integration), `entity.what.identifier` (`source.id` logical reference). Known losses (SDD 6.6): `transformation_rule`, `occurred[x]`, and `device_id` are not exported in this cycle. |

### Terminological Decisions

- **LOINC selection by evidence:**
  - `41653-7` (*Glucose [Mass/volume] in Blood by Glucometer*) only when `metadata_json` explicitly evidences `measurement_method == "glucometer"` or `device_type == "glucometer"`. Input channel (`manual`, `glico_photo`, `glico_audio`, etc.) is not treated as measurement method.
  - `2339-0` (*Glucose [Mass/volume] in Blood*) if `metadata_json.sample_type == "blood_unspecified"`.
  - `32016-8` (*Glucose [Mass/volume] in Capillary blood*) default for capillary diary entries.
- **Meal context (`Observation.component`):** Controlled local vocabulary (`https://myglico.app/fhir/CodeSystem/meal-context`) for `pre_breakfast`, `post_breakfast`, `pre_lunch`, `post_lunch`, `pre_supper`, `post_supper`, and `pre_snack`. `unspecified` / `None` omits the component; unrecognized values fail with `422 fhir_inconsistent_reading_context`. Pre-breakfast is not assumed to mean fasting.

## 4. Exclusions, Known Losses, and Internal Audit

- **Excluded data:** All UCI / `dataset` / `raw_import_record` / `import_batch_id` readings are excluded (including mixed-source readings). Free-text notes, email, CRM, photos, audio, chats, and CSCW collaborative events are never exported.
- **Known Provenance omissions (SDD 6.6):** `transformation_rule`, `occurred[x]`, and `device_id` from `GlucoseRecordSource` / `ProvenanceEvent` are not exported in `Provenance` (nor `Observation.device`) in this cycle.
- **Internal audit:** On successful generation, a `ProvenanceEvent` (`activity_type="PatientFhirExported"`) is committed with an allowlisted `metadata_json` (`actor_role`, `link_id`, `start_date`, `end_date`, `eligible_count`, `excluded_dataset_count`, `format`, `contract_version`, `confirmation`, `export_id`). If the audit commit fails, the transaction rolls back and no file is returned.

## 5. BR Core 1.7.1 Validation Status

- **Declared profiles (`meta.profile`):** Enabled by default (`include_br_core_profiles=True`) for `Patient` (`https://br-core.saude.gov.br/fhir/StructureDefinition/br-core-patient`) and `Observation` (`https://br-core.saude.gov.br/fhir/StructureDefinition/br-core-observation`) after passing the official HL7 Java FHIR Validator with `0 errors`. `Provenance` uses base FHIR R4 (no applicable BR Core profile).
- **Pinned tooling & IG artifacts:**
  - **HL7 FHIR Validator CLI:** `7.0.10` (`validator_cli.jar`, SHA-256 `ffbde7e60e6a949a0bc6f73461732f06f47fad96e2df13bd95094c83e5143e37`)
  - **Java runtime:** OpenJDK Temurin JRE `17.0.21.1+2`
  - **FHIR Core:** `hl7.fhir.r4.core#4.0.1`
  - **BR Core IG:** `br.gov.saude.br-core.fhir#1.7.1` (published at `https://hl7.org.br/fhir/core/package.tgz`, SHA-256 `bec30e630e8eafdd8b364946d72187a086c36ee4fb2b7333a4192da544822f49`), with Brazilian dependencies `br.gov.saude.terminologia.fhir` (`https://terminologia.saude.gov.br/fhir/package.tgz`, `1.1.0` mapped for `1.2.0` dependency, SHA-256 `4f6b8c45883ad4f7ea5d5bf563acf2c2974326a1c23d149d79267380ca4b827f`) and `br.gov.saude.ips.fhir` (`https://hl7.org.br/fhir/ips/package.tgz`, `1.3.0` mapped for `1.0.0` dependency, SHA-256 `960f1265428fd23c4b39a2905aa04660103125cf9dfa6d53f2ad94708b794d98`).
- **Reproducible offline validation command:**

```bash
java -Dfile.encoding=UTF-8 -jar validator_cli.jar /path/to/synthetic-bundle.json \
  -version 4.0.1 \
  -ig br.gov.saude.br-core.fhir#1.7.1 \
  -tx n/a
```

- **Positive validation result (synthetic representative bundle: 1 `Patient` with synthetic CPF, 3 `Observation`s with `glucometer`/`capillary`/`blood_unspecified` and `pre_breakfast`/`post_lunch`/`unspecified`, 3 `Provenance`s):**
  - `Success: 0 errors, 21 warnings, 0 notes`
  - **Justified warnings (all expected and non-blocking):**
    1. `dom-6` (7x, Best Practice): resources omit HTML `text` narrative; intentional for minimal clinical JSON export.
    2. `http://unitsofmeasure.org#mg/dL` (3x): validator ran in offline terminology mode (`-tx n/a`).
    3. `https://myglico.app/fhir/CodeSystem/meal-context-component` and `https://myglico.app/fhir/CodeSystem/meal-context` (4x): local controlled CodeSystems are not published on an external terminology server; documented offline in this contract.
    4. `Observation` missing `performer` (1x): `integration_text` reading had `actor_user_id=None`, so `performer` is intentionally omitted rather than fabricated.
    5. `Provenance.activity` (`https://myglico.app/fhir/CodeSystem/provenance-activity`, 6x): local CodeSystem for MyGlico ingestion channels (`manual-entry`, `glico-photo`, `integration-text`) outside the extensible `http://hl7.org/fhir/ValueSet/provenance-activity-type|4.0.1` value set.
- **Negative validation result (same synthetic bundle with `Patient.identifier` removed):**
  - `*FAILURE*: 6 errors, 21 warnings, 12 notes`
  - Triggers `br-core-pat-2`: `Constraint failed: br-core-pat-2: 'Sem CPF, o CNS é obrigatório...'` on `BRCorePatient`.
- **Automated tests:** Covered by `tests/unit/test_fhir_export_unit.py`, `tests/integration/test_fhir_export.py`, and `frontend-react/tests/fhirExport.test.mjs`.
