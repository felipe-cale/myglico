"""Token-authenticated integration access to one patient's glucose data.

The same core functions back the REST routes and the remote MCP tools, so
scope checks, confirmation rules and idempotency behave identically on both.
"""

from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.patient_time import (
    local_datetime_to_utc_naive,
    local_range_utc_bounds,
    patient_local_datetime,
    resolve_timezone,
)
from app.core.config import get_settings
from app.core.crypto import _key_from_hex
from app.core.rate_limit import consume as consume_rate_limit
from app.core.security import SessionPrincipal
from app.models.entities import (
    GlucoseRecord, GlucoseRecordSource, Patient, ProvenanceEvent, UserAccount,
)
from app.models.integration import IntegrationIdempotencyRecord, IntegrationToken
from app.services.clinical_pdf import build_patient_report_pdf, patient_report_filename
from app.services.manual_entry import create_manual_glucose_record
from app.services.reports import (
    get_patient_report_context,
    get_patient_report_period_bounds,
)

PUBLIC_INSTANCE_URL = "https://myglico.vercel.app"
TOKEN_PREFIX = "myglico_pat_"
SCOPES = ("glucose:write", "glucose:read", "report:read")
SCOPE_DESCRIPTIONS = {
    "glucose:write": "Register glucose readings (always after user confirmation).",
    "glucose:read": "List glucose readings and summaries.",
    "report:read": "Download the clinical PDF report.",
}
MAX_ACTIVE_TOKENS = 10
ALLOWED_EXPIRY_DAYS = (30, 90, 365)
DEFAULT_EXPIRY_DAYS = 90
CONNECT_CODE_TTL_SECONDS = 900
CONNECT_DEFAULT_NAME = "MyGlico Assistant"
CONNECT_CODE_CONTEXT = b"connect-code-v1"
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
GLUCOSE_MIN_MG_DL = 10.0
GLUCOSE_MAX_MG_DL = 600.0
SOURCES = ("photo", "audio", "text", "manual")
REPORT_LANGS = ("pt-BR", "en-US", "es")
LAST_3_MONTHS = "last_3_months"
# secrets.token_urlsafe(32) is 43 url-safe characters.
_TOKEN_RE = re.compile(r"^myglico_pat_[A-Za-z0-9_-]{43}$")
MAX_REPORT_PERIOD_DAYS = 366
FUTURE_TOLERANCE = timedelta(hours=24)
EARLIEST_MEASURED_AT = datetime(2000, 1, 1)


@dataclass(frozen=True)
class TokenPrincipal:
    token: IntegrationToken
    account: UserAccount
    patient: Patient
    ip_address: str = "unknown"

    @property
    def scopes(self) -> list[str]:
        return [scope for scope in SCOPES if scope in (self.token.scopes or [])]

    def require_scope(self, scope: str) -> None:
        if scope not in self.scopes:
            raise HTTPException(status_code=403, detail="insufficient_scope")


def _iso_z(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def token_hash(plaintext: str) -> str:
    """HMAC the token with the lookup key when configured, else SHA-256.

    The token carries 256 bits of entropy either way; the HMAC keeps a
    database leak from becoming an offline guessing oracle. When a key is
    configured, it must be valid (never silently degrade to plain SHA-256).
    """
    key = get_settings().lookup_hmac_key
    if key is not None and key != "":
        raw_key = _key_from_hex(key, "MYGLICO_LOOKUP_HMAC_KEY")
        return hmac.new(
            raw_key, plaintext.encode("utf-8"), hashlib.sha256
        ).hexdigest()
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def audit_event(
    db: Session,
    *,
    activity_type: str,
    entity_type: str,
    entity_id: str,
    actor_user_id: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Secret-free audit trail for token lifecycle and report downloads."""
    payload = {"entity": {entity_type: entity_id}, "activity": activity_type,
               "agent": actor_user_id}
    db.add(ProvenanceEvent(
        activity_type=activity_type,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_user_id=actor_user_id,
        source_type="integration",
        occurred_at=datetime.utcnow(),
        prov_json=payload,
        metadata_json=metadata or {},
        content_hash=hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")
        ).hexdigest(),
    ))


def token_status(token: IntegrationToken, now: datetime | None = None) -> str:
    now = now or datetime.utcnow()
    if token.revoked_at is not None:
        return "revoked"
    if token.expires_at is not None and token.expires_at <= now:
        return "expired"
    return "active"


def serialize_token(token: IntegrationToken) -> dict[str, Any]:
    """Metadata safe to list: never the plaintext token nor its hash."""
    return {
        "id": token.id,
        "name": token.name,
        "token_prefix": token.token_prefix,
        "scopes": [scope for scope in SCOPES if scope in (token.scopes or [])],
        "status": token_status(token),
        "created_at": _iso_z(token.created_at),
        "expires_at": _iso_z(token.expires_at),
        "last_used_at": _iso_z(token.last_used_at),
        "revoked_at": _iso_z(token.revoked_at),
    }


def revoke_token(
    db: Session,
    token: IntegrationToken,
    *,
    actor_user_id: str,
) -> IntegrationToken:
    """Revoke an integration token immediately and record a secret-free audit event."""
    if token.revoked_at is None:
        now = datetime.utcnow()
        result = db.execute(
            update(IntegrationToken)
            .where(
                IntegrationToken.id == token.id,
                IntegrationToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            audit_event(
                db,
                activity_type="integration_token_revoked",
                entity_type="integration_token",
                entity_id=token.id,
                actor_user_id=actor_user_id,
                metadata={"patient_id": token.patient_id},
            )
            db.commit()
        else:
            db.rollback()
        db.refresh(token)
    return token


def _active_token_count(db: Session, account_id: str, now: datetime) -> int:
    return db.scalar(
        select(func.count()).select_from(IntegrationToken).where(
            IntegrationToken.user_account_id == account_id,
            IntegrationToken.revoked_at.is_(None),
            (IntegrationToken.expires_at.is_(None)) | (IntegrationToken.expires_at > now),
        )
    ) or 0


def create_token(
    db: Session,
    *,
    account: UserAccount,
    patient: Patient,
    name: str,
    scopes: list[str],
    expires_in_days: int | None,
    client_request_id: str | None = None,
) -> tuple[IntegrationToken, str]:
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 80:
        raise HTTPException(status_code=422, detail="invalid_token_name")
    if client_request_id is not None:
        existing = db.scalar(select(IntegrationToken).where(
            IntegrationToken.user_account_id == account.id,
            IntegrationToken.client_request_id == client_request_id,
        ))
        if existing is not None:
            # The plaintext was shown once and cannot be recovered; the
            # caller should revoke this token and create a fresh one.
            raise HTTPException(status_code=409, detail="token_already_created")
    clean_scopes = [scope for scope in SCOPES if scope in set(scopes)]
    if not clean_scopes or set(scopes) - set(SCOPES):
        raise HTTPException(status_code=422, detail="invalid_scopes")
    if expires_in_days is not None and expires_in_days not in ALLOWED_EXPIRY_DAYS:
        raise HTTPException(status_code=422, detail="invalid_expiry")

    now = datetime.utcnow()
    if _active_token_count(db, account.id, now) >= MAX_ACTIVE_TOKENS:
        raise HTTPException(status_code=409, detail="token_limit_reached")

    plaintext = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token = IntegrationToken(
        user_account_id=account.id,
        patient_id=patient.id,
        name=clean_name,
        client_request_id=client_request_id,
        token_prefix=plaintext[:20],
        token_hash=token_hash(plaintext),
        scopes=clean_scopes,
        created_at=now,
        expires_at=(now + timedelta(days=expires_in_days)) if expires_in_days else None,
    )
    db.add(token)
    db.flush()
    audit_event(
        db, activity_type="integration_token_created", entity_type="integration_token",
        entity_id=token.id, actor_user_id=account.id,
        metadata={"patient_id": patient.id, "scopes": clean_scopes,
                  "expires_at": _iso_z(token.expires_at)},
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="token_already_created") from None
    db.refresh(token)
    return token, plaintext


def _bearer_value(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def _consume_auth_failure(
    ip_address: str, scope: str = "integration_auth_fail"
) -> None:
    allowed, retry_after = consume_rate_limit(scope, ip_address, ip_address)
    if not allowed:
        raise HTTPException(
            status_code=429, detail="rate_limited",
            headers={"Retry-After": str(retry_after)},
        )


def resolve_token(
    request: Request,
    db: Session,
    *,
    auth_fail_scope: str = "integration_auth_fail",
) -> TokenPrincipal:
    """Authenticate a Bearer integration token or raise 401/429."""
    ip_address = request.client.host if request.client else "unknown"
    plaintext = _bearer_value(request)
    if not plaintext or not _TOKEN_RE.fullmatch(plaintext):
        _consume_auth_failure(ip_address, scope=auth_fail_scope)
        raise HTTPException(
            status_code=401, detail="invalid_token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    hashed = token_hash(plaintext)
    now = datetime.utcnow()
    token = db.scalar(
        select(IntegrationToken).where(IntegrationToken.token_hash == hashed)
    )
    if (
        token is None
        or token.revoked_at is not None
        or (token.expires_at is not None and token.expires_at <= now)
    ):
        _consume_auth_failure(ip_address, scope=auth_fail_scope)
        raise HTTPException(
            status_code=401, detail="invalid_token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    account = db.get(UserAccount, token.user_account_id)
    patient = db.get(Patient, token.patient_id)
    if (
        account is None
        or account.account_status != "active"
        or patient is None
        or patient.user_account_id != account.id
    ):
        _consume_auth_failure(ip_address, scope=auth_fail_scope)
        raise HTTPException(
            status_code=401, detail="invalid_token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    allowed, retry_after = consume_rate_limit("integration_api", ip_address, token.id)
    if not allowed:
        raise HTTPException(
            status_code=429, detail="rate_limited",
            headers={"Retry-After": str(retry_after)},
        )
    # Throttled telemetry: at most one write per hour, via a direct UPDATE,
    # and a telemetry failure must never fail the clinical operation.
    if token.last_used_at is None or now - token.last_used_at > timedelta(hours=1):
        try:
            db.execute(
                update(IntegrationToken)
                .where(IntegrationToken.id == token.id)
                .values(last_used_at=now)
            )
            db.commit()
            db.refresh(token)
            db.refresh(account)
            db.refresh(patient)
        except Exception:
            db.rollback()
    return TokenPrincipal(
        token=token, account=account, patient=patient, ip_address=ip_address
    )


_ACCOUNT_SCOPED_LIMITS = frozenset({"integration_report", "integration_report_prepare"})


def _consume(principal: TokenPrincipal, scope: str) -> None:
    identity = principal.account.id if scope in _ACCOUNT_SCOPED_LIMITS else principal.token.id
    allowed, retry_after = consume_rate_limit(scope, principal.ip_address, identity)
    if not allowed:
        raise HTTPException(
            status_code=429, detail="rate_limited",
            headers={"Retry-After": str(retry_after)},
        )


def me_payload(principal: TokenPrincipal) -> dict[str, Any]:
    scopes = principal.scopes
    return {
        "service": "myglico",
        "patient": {
            "id": principal.patient.id,
            "name": principal.patient.display_name,
            "timezone": principal.patient.timezone,
        },
        "token": {
            "name": principal.token.name,
            "token_prefix": principal.token.token_prefix,
            "expires_at": _iso_z(principal.token.expires_at),
        },
        "scopes": scopes,
        "capabilities": {
            "register_glucose": "glucose:write" in scopes,
            "list_glucose_readings": "glucose:read" in scopes,
            "glucose_summary": "glucose:read" in scopes,
            "report_pdf": "report:read" in scopes,
        },
    }


_UNSET = object()


def _latest_sources_by_record_id(db: Session, record_ids: list[str]) -> dict[str, str]:
    if not record_ids:
        return {}
    rows = db.scalars(
        select(GlucoseRecordSource)
        .where(GlucoseRecordSource.glucose_record_id.in_(record_ids))
        .order_by(
            GlucoseRecordSource.glucose_record_id,
            GlucoseRecordSource.entered_at.desc(),
            GlucoseRecordSource.id.desc(),
        )
    ).all()
    latest: dict[str, str] = {}
    for row in rows:
        if row.glucose_record_id not in latest:
            latest[row.glucose_record_id] = row.source_type
    return latest


def serialize_reading(
    db: Session,
    record: GlucoseRecord,
    patient: Patient,
    *,
    source_type: Any = _UNSET,
) -> dict[str, Any]:
    if source_type is _UNSET:
        source = db.scalar(
            select(GlucoseRecordSource)
            .where(GlucoseRecordSource.glucose_record_id == record.id)
            .order_by(GlucoseRecordSource.entered_at.desc(), GlucoseRecordSource.id.desc())
            .limit(1)
        )
        resolved_source = source.source_type if source else None
    else:
        resolved_source = source_type
    return {
        "id": record.id,
        "measured_at": patient_local_datetime(record.measured_at, patient.timezone).isoformat(),
        "measured_at_utc": _iso_z(record.measured_at),
        "timezone": patient.timezone,
        "glucose_mg_dl": record.glucose_mg_dl,
        "unit": "mg/dL",
        "context_label": record.context_label,
        "notes": record.notes,
        "source_type": resolved_source,
    }


def _request_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def register_glucose(
    db: Session,
    principal: TokenPrincipal,
    *,
    glucose_mg_dl: float,
    measured_at: datetime,
    user_confirmed: bool,
    idempotency_key: str,
    context_label: str | None = None,
    notes: str | None = None,
    source: str = "manual",
) -> dict[str, Any]:
    principal.require_scope("glucose:write")
    _consume(principal, "integration_write")
    if user_confirmed is not True:
        raise HTTPException(status_code=422, detail="user_confirmation_required")
    if not (GLUCOSE_MIN_MG_DL <= float(glucose_mg_dl) <= GLUCOSE_MAX_MG_DL):
        raise HTTPException(status_code=422, detail="glucose_out_of_range")
    if source not in SOURCES:
        raise HTTPException(status_code=422, detail="invalid_source")
    if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 128:
        raise HTTPException(status_code=422, detail="invalid_idempotency_key")
    if context_label is not None and (not isinstance(context_label, str) or len(context_label) > 80):
        raise HTTPException(status_code=422, detail="invalid_context_label")
    if notes is not None and (not isinstance(notes, str) or len(notes) > 2000):
        raise HTTPException(status_code=422, detail="invalid_notes")

    context_label = context_label.strip() if context_label else None
    notes = notes.strip() if notes else None
    patient = principal.patient
    measured_utc = local_datetime_to_utc_naive(measured_at, patient.timezone)
    if measured_utc > datetime.utcnow() + FUTURE_TOLERANCE:
        raise HTTPException(status_code=422, detail="measured_at_in_future")
    if measured_utc < EARLIEST_MEASURED_AT:
        raise HTTPException(status_code=422, detail="measured_at_too_old")
    canonical = {
        "glucose_mg_dl": float(glucose_mg_dl),
        "measured_at_utc": measured_utc.isoformat(),
        "context_label": context_label,
        "notes": notes,
        "source": source,
    }
    request_hash = _request_hash(canonical)

    existing = db.scalar(
        select(IntegrationIdempotencyRecord).where(
            IntegrationIdempotencyRecord.patient_id == patient.id,
            IntegrationIdempotencyRecord.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        return _idempotent_replay(db, principal, existing, request_hash)

    try:
        record = create_manual_glucose_record(
            db,
            patient=patient,
            measured_at=measured_at,
            glucose_mg_dl=float(glucose_mg_dl),
            context_label=context_label,
            notes=notes,
            actor_user_id=principal.account.id,
            commit=False,
            source_type=f"integration_{source}",
            source_metadata={"integration_token_id": principal.token.id},
        )
        db.add(
            IntegrationIdempotencyRecord(
                integration_token_id=principal.token.id,
                patient_id=patient.id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                glucose_record_id=record.id,
            )
        )
        db.commit()
    except IntegrityError:
        # A concurrent request with the same key won; replay its receipt.
        db.rollback()
        existing = db.scalar(
            select(IntegrationIdempotencyRecord).where(
                IntegrationIdempotencyRecord.patient_id == patient.id,
                IntegrationIdempotencyRecord.idempotency_key == idempotency_key,
            )
        )
        if existing is None:
            raise
        return _idempotent_replay(db, principal, existing, request_hash)
    db.refresh(record)
    db.refresh(patient)
    return {
        "glucose_record": serialize_reading(db, record, patient),
        "duplicate": False,
    }


def _idempotent_replay(
    db: Session,
    principal: TokenPrincipal,
    existing: IntegrationIdempotencyRecord,
    request_hash: str,
) -> dict[str, Any]:
    if existing.request_hash != request_hash:
        raise HTTPException(status_code=409, detail="idempotency_key_conflict")
    record = db.get(GlucoseRecord, existing.glucose_record_id)
    if record is None or record.patient_id != principal.patient.id:
        raise HTTPException(status_code=409, detail="idempotency_key_conflict")
    return {
        "glucose_record": serialize_reading(db, record, principal.patient),
        "duplicate": True,
    }


def _subtract_months(day: date, months: int) -> date:
    month_index = (day.year * 12 + day.month - 1) - months
    year, month = divmod(month_index, 12)
    month += 1
    clamped_day = min(day.day, calendar.monthrange(year, month)[1])
    return date(year, month, clamped_day)


def last_3_months_period(patient: Patient, today: date | None = None) -> tuple[date, date]:
    """Inclusive last-3-calendar-months window ending today (patient timezone).

    Ends today and starts the day after the same calendar day three months
    earlier, e.g. 2026-12-12 -> 2026-09-13..2026-12-12.
    """
    end = today or datetime.now(resolve_timezone(patient.timezone)).date()
    start = _subtract_months(end, 3) + timedelta(days=1)
    return start, end


def resolve_period(
    patient: Patient,
    *,
    preset: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    default_preset: str | None = None,
) -> tuple[date, date]:
    if preset is not None and preset != LAST_3_MONTHS:
        raise HTTPException(status_code=422, detail="invalid_preset")
    if preset == LAST_3_MONTHS:
        if start_date is not None or end_date is not None:
            raise HTTPException(status_code=422, detail="preset_with_explicit_period")
        return last_3_months_period(patient)
    if start_date is None and end_date is None:
        if default_preset == LAST_3_MONTHS:
            return last_3_months_period(patient)
        raise HTTPException(status_code=422, detail="period_required")
    if start_date is None or end_date is None:
        raise HTTPException(status_code=422, detail="period_required")
    if start_date > end_date:
        raise HTTPException(status_code=422, detail="invalid_period")
    if (end_date - start_date).days > 366 * 5:
        raise HTTPException(status_code=422, detail="period_too_large")
    return start_date, end_date


def _period_payload(patient: Patient, start: date, end: date) -> dict[str, Any]:
    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "timezone": patient.timezone,
    }


def _readings_query(patient: Patient, start: date, end: date):
    start_dt, end_dt = local_range_utc_bounds(start, end, patient.timezone)
    return select(GlucoseRecord).where(
        GlucoseRecord.patient_id == patient.id,
        GlucoseRecord.measured_at >= start_dt,
        GlucoseRecord.measured_at < end_dt,
    )


def list_readings(
    db: Session,
    principal: TokenPrincipal,
    *,
    preset: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    principal.require_scope("glucose:read")
    if not (1 <= limit <= 200):
        raise HTTPException(status_code=422, detail="invalid_limit")
    start, end = resolve_period(
        principal.patient, preset=preset, start_date=start_date, end_date=end_date,
        default_preset=LAST_3_MONTHS,
    )
    records = db.scalars(
        _readings_query(principal.patient, start, end)
        .order_by(GlucoseRecord.measured_at.desc(), GlucoseRecord.id.desc())
        .limit(limit)
    ).all()
    sources = _latest_sources_by_record_id(db, [record.id for record in records])
    return {
        "period": _period_payload(principal.patient, start, end),
        "count": len(records),
        "readings": [
            serialize_reading(
                db, record, principal.patient, source_type=sources.get(record.id)
            )
            for record in records
        ],
    }


def glucose_summary(
    db: Session,
    principal: TokenPrincipal,
    *,
    preset: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict[str, Any]:
    principal.require_scope("glucose:read")
    start, end = resolve_period(
        principal.patient, preset=preset, start_date=start_date, end_date=end_date,
        default_preset=LAST_3_MONTHS,
    )
    start_dt, end_dt = local_range_utc_bounds(start, end, principal.patient.timezone)
    count, average, minimum, maximum = db.execute(
        select(
            func.count(GlucoseRecord.id),
            func.avg(GlucoseRecord.glucose_mg_dl),
            func.min(GlucoseRecord.glucose_mg_dl),
            func.max(GlucoseRecord.glucose_mg_dl),
        ).where(
            GlucoseRecord.patient_id == principal.patient.id,
            GlucoseRecord.measured_at >= start_dt,
            GlucoseRecord.measured_at < end_dt,
        )
    ).one()
    return {
        "period": _period_payload(principal.patient, start, end),
        "unit": "mg/dL",
        "count": int(count or 0),
        "avg_glucose_mg_dl": round(float(average), 1) if average is not None else None,
        "min_glucose_mg_dl": float(minimum) if minimum is not None else None,
        "max_glucose_mg_dl": float(maximum) if maximum is not None else None,
    }


def _validate_report_request(
    db: Session,
    principal: TokenPrincipal,
    *,
    preset: str | None,
    start_date: date | None,
    end_date: date | None,
    lang: str,
    rate_limit_scope: str,
) -> tuple[date, date, str]:
    principal.require_scope("report:read")
    _consume(principal, rate_limit_scope)
    if lang not in REPORT_LANGS:
        raise HTTPException(status_code=422, detail="invalid_lang")
    start, end = resolve_period(
        principal.patient, preset=preset, start_date=start_date, end_date=end_date,
        default_preset=LAST_3_MONTHS,
    )
    if (end - start).days > MAX_REPORT_PERIOD_DAYS:
        raise HTTPException(status_code=422, detail="period_too_large")
    # The report context clamps to available data; never silently deliver a
    # PDF for a different period than requested.
    bounds_start, bounds_end = local_range_utc_bounds(start, end, principal.patient.timezone)
    reading_count = db.scalar(
        select(func.count()).select_from(GlucoseRecord).where(
            GlucoseRecord.patient_id == principal.patient.id,
            GlucoseRecord.measured_at >= bounds_start,
            GlucoseRecord.measured_at < bounds_end,
        )
    ) or 0
    if reading_count == 0:
        raise HTTPException(status_code=422, detail="no_readings_in_period")
    return start, end, lang


def _report_context(
    db: Session,
    principal: TokenPrincipal,
    *,
    preset: str | None,
    start_date: date | None,
    end_date: date | None,
    lang: str,
) -> tuple[dict[str, Any], date, date, str]:
    start, end, lang = _validate_report_request(
        db,
        principal,
        preset=preset,
        start_date=start_date,
        end_date=end_date,
        lang=lang,
        rate_limit_scope="integration_report",
    )
    context = get_patient_report_context(
        db, principal.patient.id, start_date=start, end_date=end
    )
    if context is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    return context, start, end, lang


def report_pdf(
    db: Session,
    principal: TokenPrincipal,
    *,
    preset: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    lang: str = "pt-BR",
) -> tuple[bytes, str, dict[str, str]]:
    context, start, end, lang = _report_context(
        db, principal, preset=preset, start_date=start_date, end_date=end_date, lang=lang
    )
    pdf = build_patient_report_pdf(context, lang=lang)
    filename = patient_report_filename(context, lang=lang)
    audit_event(
        db, activity_type="integration_report_downloaded", entity_type="patient",
        entity_id=principal.patient.id, actor_user_id=principal.account.id,
        metadata={"integration_token_id": principal.token.id,
                  "start_date": start.isoformat(), "end_date": end.isoformat(),
                  "lang": lang},
    )
    db.commit()
    filters = context.get("filters") or {}
    # Effective (possibly clamped) period, so REST clients can tell when the
    # report window differs from the requested one.
    period_headers = {
        "X-MyGlico-Report-Requested-Start": start.isoformat(),
        "X-MyGlico-Report-Requested-End": end.isoformat(),
        "X-MyGlico-Report-Start": str(filters.get("start_date") or start.isoformat()),
        "X-MyGlico-Report-End": str(filters.get("end_date") or end.isoformat()),
    }
    return pdf, filename, period_headers


def report_download_info(
    db: Session,
    principal: TokenPrincipal,
    *,
    preset: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    lang: str = "pt-BR",
) -> dict[str, Any]:
    """MCP report result: where to download, never the PDF bytes themselves."""
    start, end, lang = _validate_report_request(
        db,
        principal,
        preset=preset,
        start_date=start_date,
        end_date=end_date,
        lang=lang,
        rate_limit_scope="integration_report_prepare",
    )
    bounds = get_patient_report_period_bounds(
        db,
        principal.patient.id,
        start_date=start,
        end_date=end,
        patient=principal.patient,
    )
    if bounds is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    _patient, _latest_run, _avail_start, _avail_end, resolved_start, resolved_end = bounds
    if preset == LAST_3_MONTHS:
        params: dict[str, str] = {"preset": LAST_3_MONTHS, "lang": lang}
    else:
        params = {"start_date": start.isoformat(), "end_date": end.isoformat(), "lang": lang}
    effective_start = resolved_start.isoformat() if resolved_start else start.isoformat()
    effective_end = resolved_end.isoformat() if resolved_end else end.isoformat()
    return {
        "period": _period_payload(principal.patient, start, end),
        # The report generator clamps to the available data window.
        "report_period": {
            "start_date": effective_start,
            "end_date": effective_end,
            "timezone": principal.patient.timezone,
        },
        "lang": lang,
        # Generic filename: the REST download keeps the existing patient
        # filename in Content-Disposition, but MCP results and agent-saved
        # files should not carry the patient name unnecessarily.
        "filename": f"myglico-report-{effective_start}-{effective_end}.pdf",
        "download_path": "/api/integration/report.pdf?" + urlencode(params),
        "download_instructions": (
            "Download download_path from the MyGlico instance with the same "
            "Authorization: Bearer <token> header, then deliver the PDF file "
            "to the user. The PDF is not embedded in this result."
        ),
    }


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _connect_signing_key() -> bytes:
    raw_key = _key_from_hex(get_settings().lookup_hmac_key, "MYGLICO_LOOKUP_HMAC_KEY")
    return hmac.new(raw_key, CONNECT_CODE_CONTEXT, hashlib.sha256).digest()


def start_connect() -> dict[str, Any]:
    """Generate an inactive personal token and a short-lived signed activation link."""
    plaintext = TOKEN_PREFIX + secrets.token_urlsafe(32)
    hashed = token_hash(plaintext)
    prefix = plaintext[:20]
    scopes = list(SCOPES)
    payload = {
        "th": hashed,
        "tp": prefix,
        "sc": scopes,
        "exp": int(time.time()) + CONNECT_CODE_TTL_SECONDS,
        "n": secrets.token_urlsafe(12),
    }
    payload_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        _connect_signing_key(), payload_b64.encode("ascii"), hashlib.sha256
    ).digest()
    code = f"{payload_b64}.{_b64url_encode(signature)}"
    activation_path = f"/connect?code={code}"
    base_url = get_settings().public_instance_url.rstrip("/")
    return {
        "token": plaintext,
        "token_prefix": prefix,
        "scopes": scopes,
        "expires_in_seconds": CONNECT_CODE_TTL_SECONDS,
        "token_expires_in_days": DEFAULT_EXPIRY_DAYS,
        "activation_path": activation_path,
        "activation_url": f"{base_url}{activation_path}",
    }


def verify_connect_code(code: str) -> tuple[dict[str, Any] | None, str | None]:
    """Verify HMAC signature, schema, and expiry of an activation code."""
    if not isinstance(code, str) or not code or len(code) > 2048:
        return None, "invalid"
    parts = code.split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None, "invalid"
    payload_b64, sig_b64 = parts
    try:
        actual_sig = _b64url_decode(sig_b64)
        expected_sig = hmac.new(
            _connect_signing_key(), payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
    except (ValueError, UnicodeEncodeError):
        return None, "invalid"
    if not hmac.compare_digest(actual_sig, expected_sig):
        return None, "invalid"
    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "invalid"
    if not isinstance(payload, dict):
        return None, "invalid"

    th = payload.get("th")
    tp = payload.get("tp")
    sc = payload.get("sc")
    exp = payload.get("exp")
    nonce = payload.get("n")
    if (
        not isinstance(th, str) or not _HEX64_RE.fullmatch(th)
        or not isinstance(tp, str) or not tp.startswith(TOKEN_PREFIX) or len(tp) > 32
        or not isinstance(sc, list) or not sc or any(s not in SCOPES for s in sc)
        or isinstance(exp, bool) or not isinstance(exp, int)
        or not isinstance(nonce, str) or not nonce
    ):
        return None, "invalid"
    if exp <= int(time.time()):
        return None, "expired"
    return {**payload, "sc": [s for s in SCOPES if s in set(sc)]}, None


def get_connect_status(
    db: Session, code: str, principal: SessionPrincipal | None
) -> dict[str, Any]:
    """Return safe activation-page status without exposing health data or DB oracles."""
    payload, err = verify_connect_code(code)
    if err is not None or payload is None:
        return {
            "valid": False,
            "status": err or "invalid",
            "authenticated": principal is not None,
        }
    if principal is None:
        return {
            "valid": True,
            "status": "needs_login",
            "authenticated": False,
            "expires_in_days": DEFAULT_EXPIRY_DAYS,
            "scopes": payload["sc"],
        }
    if principal.patient is None:
        return {
            "valid": True,
            "status": "doctor_not_allowed",
            "authenticated": True,
            "can_activate": False,
            "reason": "patient_only",
        }
    existing = db.scalar(
        select(IntegrationToken.id).where(IntegrationToken.token_hash == payload["th"])
    )
    if existing is not None:
        return {
            "valid": False,
            "status": "already_used",
            "authenticated": True,
            "can_activate": False,
            "reason": "activation_code_already_used",
        }
    return {
        "valid": True,
        "status": "ready",
        "authenticated": True,
        "can_activate": True,
        "patient_name": principal.patient.name,
        "expires_in_days": DEFAULT_EXPIRY_DAYS,
        "scopes": payload["sc"],
    }


def activate_connect_code(
    db: Session, *, code: str, principal: SessionPrincipal
) -> IntegrationToken:
    """Activate a signed connect code for a patient session (single-use)."""
    if principal.patient is None:
        raise HTTPException(status_code=403, detail="patient_only")
    payload, err = verify_connect_code(code)
    if err == "expired":
        raise HTTPException(status_code=400, detail="expired_activation_code")
    if err is not None or payload is None:
        raise HTTPException(status_code=400, detail="invalid_activation_code")

    existing = db.scalar(
        select(IntegrationToken.id).where(IntegrationToken.token_hash == payload["th"])
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="activation_code_already_used")

    now = datetime.utcnow()
    if _active_token_count(db, principal.account.id, now) >= MAX_ACTIVE_TOKENS:
        raise HTTPException(status_code=409, detail="token_limit_reached")

    token = IntegrationToken(
        user_account_id=principal.account.id,
        patient_id=principal.patient.id,
        name=CONNECT_DEFAULT_NAME,
        token_prefix=payload["tp"],
        token_hash=payload["th"],
        scopes=payload["sc"],
        created_at=now,
        expires_at=now + timedelta(days=DEFAULT_EXPIRY_DAYS),
    )
    try:
        db.add(token)
        db.flush()
        audit_event(
            db,
            activity_type="integration_token_created",
            entity_type="integration_token",
            entity_id=token.id,
            actor_user_id=principal.account.id,
            metadata={
                "patient_id": principal.patient.id,
                "scopes": payload["sc"],
                "expires_at": _iso_z(token.expires_at),
                "via": "connect",
            },
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="activation_code_already_used") from None
    db.refresh(token)
    return token
