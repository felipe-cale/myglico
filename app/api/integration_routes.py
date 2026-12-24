"""Integration-token management, Bearer REST API and remote MCP endpoint.

Token management uses the browser session + the existing CSRF scheme. The
data endpoints and ``POST /api/mcp`` use ``Authorization: Bearer <token>``
with a personal integration token created by the patient at /integrations.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import (
    BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt,
    ValidationError, field_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.rate_limit import consume as consume_rate_limit
from app.core.security import SessionPrincipal, require_session, resolve_session
from app.db.session import get_db
from app.models.integration import IntegrationToken
from app.services import integration as svc
from app.core.crypto import verify_password
from app.services.glico import csrf_token, is_same_origin, require_csrf

router = APIRouter()

MCP_SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")
MCP_DEFAULT_PROTOCOL = "2025-06-18"


# --------------------------------------------------------------------------
# Payloads
# --------------------------------------------------------------------------

class TokenCreatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    # Step-up: minting a long-lived credential requires the current
    # password, not just a live session.
    current_password: SecretStr = Field(min_length=1, max_length=512)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=36)
    scopes: list[str] = Field(min_length=1, max_length=3)
    # Omitted -> 90 days. Explicit null -> no expiry.
    expires_in_days: int | None = svc.DEFAULT_EXPIRY_DAYS

    @field_validator("name")
    @classmethod
    def _name_must_not_be_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped


class ConnectActivatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=2048)


class GlucoseRegisterPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    glucose_mg_dl: float = Field(ge=svc.GLUCOSE_MIN_MG_DL, le=svc.GLUCOSE_MAX_MG_DL)
    measured_at: datetime
    user_confirmed: StrictBool
    idempotency_key: str = Field(min_length=1, max_length=128)
    context_label: str | None = Field(default=None, max_length=80)
    notes: str | None = Field(default=None, max_length=2000)
    source: Literal["photo", "audio", "text", "manual"] = "manual"

    @field_validator("glucose_mg_dl", mode="before")
    @classmethod
    def _glucose_must_be_a_number(cls, value: object) -> object:
        if isinstance(value, bool) or isinstance(value, str):
            raise ValueError("glucose_mg_dl must be a number")
        return value

    @field_validator("measured_at", mode="before")
    @classmethod
    def _measured_at_must_be_string(cls, value: object) -> object:
        if not isinstance(value, str):
            raise ValueError("measured_at must be an ISO 8601 string")
        return value


class _McpMeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _McpPeriodArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: Literal["last_3_months"] | None = None
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _date_must_be_string(cls, value: object) -> object:
        if value is not None and not isinstance(value, str):
            raise ValueError("date must be an ISO YYYY-MM-DD string")
        return value


class _McpListArgs(_McpPeriodArgs):
    limit: StrictInt = Field(default=50, ge=1, le=200)


class _McpReportArgs(_McpPeriodArgs):
    lang: Literal["pt-BR", "en-US", "es"] = "pt-BR"


# --------------------------------------------------------------------------
# Discovery (public, no personal data)
# --------------------------------------------------------------------------

def discovery_payload(request: Request) -> dict[str, Any]:
    base_url = str(request.base_url).rstrip("/")
    public_url = svc.get_settings().public_instance_url.rstrip("/")
    return {
        "service": "myglico",
        "name": "MyGlico",
        "instance_url": base_url,
        "public_instance_url": public_url,
        "token_page": "/integrations",
        "token_page_url": f"{base_url}/integrations",
        "management_page": "/integrations",
        "management_page_url": f"{base_url}/integrations",
        "connect_page": "/connect",
        "connect_page_url": f"{base_url}/connect",
        "connect": {
            "start": "POST /api/integration/connect/start",
            "activate_page": "/connect",
            "activate_url": f"{base_url}/connect",
            "check": "GET /api/integration/connect/check",
            "disconnect": "POST /api/integration/disconnect",
            "manage_page": "/integrations",
            "manage_url": f"{base_url}/integrations",
        },
        "discovery_url": f"{base_url}/api/integration/discovery",
        "skill": {
            "install_url": f"{base_url}/skill/INSTALL.md",
            "skill_url": f"{base_url}/skill/SKILL.md",
            "helper_url": f"{base_url}/skill/scripts/myglico_mcp.py",
            "version_url": f"{base_url}/skill/version.json",
        },
        "mcp_endpoint": "/api/mcp",
        "mcp_url": f"{base_url}/api/mcp",
        "auth": {
            "type": "bearer",
            "header": "Authorization: Bearer <token>",
            "token_format": "myglico_pat_...",
            "how_to_get_a_token": (
                "Call POST /api/integration/connect/start to generate a local "
                "token and short-lived activation link (/connect?code=...). "
                "Store the token locally, send the link to the patient to log in "
                "and confirm the connection, and poll GET /api/integration/connect/check "
                "with the Bearer token. Call POST /api/integration/disconnect with the "
                "Bearer token to revoke it."
            ),
        },
        "scopes": [
            {"name": scope, "description": svc.SCOPE_DESCRIPTIONS[scope]}
            for scope in svc.SCOPES
        ],
        "tools": [tool["name"] for tool in MCP_TOOLS],
        "rest_endpoints": [
            "POST /api/integration/connect/start",
            "GET /api/integration/connect/check",
            "POST /api/integration/disconnect",
            "GET /api/integration/me",
            "POST /api/integration/glucose-records",
            "GET /api/integration/glucose-records",
            "GET /api/integration/glucose-summary",
            "GET /api/integration/report.pdf",
        ],
        "notes": [
            "Registering a reading requires user_confirmed=true: always show "
            "the extracted value, time and context to the user first.",
            "preset=last_3_months is the inclusive period ending today in "
            "the patient timezone, starting the day after the same calendar "
            "day three months earlier.",
        ],
    }


@router.get("/api/integration/discovery")
def integration_discovery(request: Request) -> dict[str, Any]:
    return discovery_payload(request)


# --------------------------------------------------------------------------
# Token management (browser session + CSRF, patients only)
# --------------------------------------------------------------------------

def _require_patient(principal: SessionPrincipal) -> None:
    if principal.patient is None:
        raise HTTPException(status_code=403, detail="patient_only")


@router.get("/api/integration/csrf")
def integration_csrf(
    principal: SessionPrincipal = Depends(require_session),
) -> dict[str, str]:
    return {"token": csrf_token(principal.session.id)}


@router.get("/api/integration/tokens")
def list_tokens(
    principal: SessionPrincipal = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_patient(principal)
    tokens = db.scalars(
        select(IntegrationToken)
        .where(IntegrationToken.user_account_id == principal.account.id)
        .order_by(IntegrationToken.created_at.desc(), IntegrationToken.id.desc())
    ).all()
    return {
        "tokens": [svc.serialize_token(token) for token in tokens],
        "scopes": [
            {"name": scope, "description": svc.SCOPE_DESCRIPTIONS[scope]}
            for scope in svc.SCOPES
        ],
        "max_active_tokens": svc.MAX_ACTIVE_TOKENS,
    }


@router.post("/api/integration/tokens", status_code=201)
def create_token(
    payload: TokenCreatePayload,
    request: Request,
    principal: SessionPrincipal = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_patient(principal)
    require_csrf(request, principal)
    ip_address = request.client.host if request.client else "unknown"
    allowed, retry_after = consume_rate_limit(
        "integration_token_create", ip_address, principal.account.id
    )
    if not allowed:
        raise HTTPException(
            status_code=429, detail="rate_limited",
            headers={"Retry-After": str(retry_after)},
        )
    if not verify_password(
        payload.current_password.get_secret_value(), principal.account.password_hash
    ):
        raise HTTPException(status_code=403, detail="invalid_current_password")
    assert principal.patient is not None  # narrowed by _require_patient
    token, plaintext = svc.create_token(
        db,
        account=principal.account,
        patient=principal.patient,
        name=payload.name,
        scopes=payload.scopes,
        expires_in_days=payload.expires_in_days,
        client_request_id=payload.client_request_id,
    )
    return {
        # Shown exactly once; only the hash is stored server-side.
        "token": plaintext,
        "integration_token": svc.serialize_token(token),
        "warning": "Copy this token now. It will not be shown again.",
    }


@router.post("/api/integration/tokens/{token_id}/revoke")
def revoke_token(
    token_id: str,
    request: Request,
    principal: SessionPrincipal = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_patient(principal)
    require_csrf(request, principal)
    token = db.scalar(
        select(IntegrationToken).where(
            IntegrationToken.id == token_id,
            IntegrationToken.user_account_id == principal.account.id,
        )
    )
    if token is None:
        raise HTTPException(status_code=404, detail="token_not_found")
    svc.revoke_token(db, token, actor_user_id=principal.account.id)
    return {"integration_token": svc.serialize_token(token)}


# --------------------------------------------------------------------------
# Simple assistant connect flow (public start -> patient session activate)
# --------------------------------------------------------------------------

def _rate_limit_or_429(scope: str, ip_address: str, identity: str) -> None:
    allowed, retry_after = consume_rate_limit(scope, ip_address, identity)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="rate_limited",
            headers={"Retry-After": str(retry_after)},
        )


@router.post("/api/integration/connect/start")
def connect_start(request: Request) -> dict[str, Any]:
    ip_address = request.client.host if request.client else "unknown"
    _rate_limit_or_429("integration_connect_start", ip_address, ip_address)
    return svc.start_connect()


@router.get("/api/integration/connect/status")
def connect_status(
    request: Request,
    code: str = Query(default="", max_length=2048),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    ip_address = request.client.host if request.client else "unknown"
    _rate_limit_or_429("integration_connect_status", ip_address, ip_address)
    principal = resolve_session(request, db)
    return svc.get_connect_status(db, code, principal)


@router.post("/api/integration/connect/activate")
def connect_activate(
    payload: ConnectActivatePayload,
    request: Request,
    principal: SessionPrincipal = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_csrf(request, principal)
    ip_address = request.client.host if request.client else "unknown"
    _rate_limit_or_429("integration_connect_activate", ip_address, principal.account.id)
    token = svc.activate_connect_code(db, code=payload.code, principal=principal)
    return {
        "activated": True,
        "integration_token": svc.serialize_token(token),
    }


@router.get("/api/integration/connect/check")
def connect_check(
    request: Request, db: Session = Depends(get_db)
) -> dict[str, bool]:
    svc.resolve_token(request, db, auth_fail_scope="integration_connect_check")
    return {"active": True}


@router.post("/api/integration/disconnect")
def integration_disconnect(
    request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    principal = svc.resolve_token(request, db)
    svc._consume(principal, "integration_disconnect")
    svc.revoke_token(db, principal.token, actor_user_id=principal.account.id)
    return {
        "disconnected": True,
        "integration_token": svc.serialize_token(principal.token),
    }


# --------------------------------------------------------------------------
# Bearer REST API
# --------------------------------------------------------------------------

@router.get("/api/integration/me")
def integration_me(
    request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    return svc.me_payload(svc.resolve_token(request, db))


@router.post("/api/integration/glucose-records", status_code=201)
def integration_register_glucose(
    payload: GlucoseRegisterPayload,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    principal = svc.resolve_token(request, db)
    result = svc.register_glucose(
        db,
        principal,
        glucose_mg_dl=payload.glucose_mg_dl,
        measured_at=payload.measured_at,
        user_confirmed=payload.user_confirmed,
        idempotency_key=payload.idempotency_key,
        context_label=payload.context_label,
        notes=payload.notes,
        source=payload.source,
    )
    return JSONResponse(status_code=200 if result["duplicate"] else 201, content=result)


@router.get("/api/integration/glucose-records")
def integration_list_glucose(
    request: Request,
    preset: str | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    principal = svc.resolve_token(request, db)
    return svc.list_readings(
        db, principal, preset=preset, start_date=start_date, end_date=end_date, limit=limit
    )


@router.get("/api/integration/glucose-summary")
def integration_glucose_summary(
    request: Request,
    preset: str | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    principal = svc.resolve_token(request, db)
    return svc.glucose_summary(
        db, principal, preset=preset, start_date=start_date, end_date=end_date
    )


@router.get("/api/integration/report.pdf")
def integration_report_pdf(
    request: Request,
    preset: str | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    lang: str = Query(default="pt-BR"),
    db: Session = Depends(get_db),
) -> Response:
    principal = svc.resolve_token(request, db)
    pdf, filename, period_headers = svc.report_pdf(
        db, principal, preset=preset, start_date=start_date, end_date=end_date, lang=lang
    )
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            **period_headers,
        },
    )


# --------------------------------------------------------------------------
# Remote MCP (Streamable HTTP, JSON-RPC 2.0, Bearer required)
# --------------------------------------------------------------------------

_PERIOD_PROPERTIES = {
    "preset": {
        "type": "string",
        "enum": [svc.LAST_3_MONTHS],
        "description": (
            "Inclusive period ending today in the patient timezone, starting "
            "the day after the same calendar day three months earlier."
        ),
    },
    "start_date": {"type": "string", "format": "date", "description": "Patient-local start date (YYYY-MM-DD), inclusive."},
    "end_date": {"type": "string", "format": "date", "description": "Patient-local end date (YYYY-MM-DD), inclusive."},
}

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "myglico_me",
        "title": "MyGlico account",
        "description": "Who this token belongs to: patient, timezone, scopes and capabilities.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "myglico_register_glucose",
        "title": "Register glucose reading",
        "description": (
            "Register one glucose reading in MyGlico. Only call after showing the "
            "extracted value, unit (mg/dL), time and context to the user and "
            "receiving their explicit confirmation in this conversation "
            "(user_confirmed=true). If the user corrects any field, show the "
            "corrected reading and confirm again. Never invent a value for HI/LO "
            "meter displays. Reuse the same idempotency_key when retrying the "
            "same reading."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "glucose_mg_dl": {"type": "number", "minimum": svc.GLUCOSE_MIN_MG_DL, "maximum": svc.GLUCOSE_MAX_MG_DL},
                "measured_at": {"type": "string", "description": "ISO 8601 datetime; naive values are patient-local time."},
                "user_confirmed": {"type": "boolean", "description": "Must be true: the user reviewed and confirmed this exact reading."},
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
                "context_label": {"type": "string", "maxLength": 80, "description": "e.g. pre_breakfast, post_lunch."},
                "notes": {"type": "string", "maxLength": 2000},
                "source": {"type": "string", "enum": list(svc.SOURCES), "default": "manual"},
            },
            "required": ["glucose_mg_dl", "measured_at", "user_confirmed", "idempotency_key"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "myglico_list_glucose_readings",
        "title": "List glucose readings",
        "description": "List glucose readings for a period (default: last 3 months), newest first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PERIOD_PROPERTIES,
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "myglico_glucose_summary",
        "title": "Glucose summary",
        "description": "Count, average, min and max glucose (mg/dL) for a period (default: last 3 months).",
        "inputSchema": {
            "type": "object",
            "properties": dict(_PERIOD_PROPERTIES),
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "myglico_report_pdf",
        "title": "Clinical PDF report",
        "description": (
            "Prepare the clinical PDF report for a period (default: last 3 months). "
            "Returns the period, filename and a relative download_path; download it "
            "with the same Bearer token and deliver the file. The PDF bytes are "
            "never embedded in the tool result."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_PERIOD_PROPERTIES,
                "lang": {"type": "string", "enum": list(svc.REPORT_LANGS), "default": "pt-BR"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]


def _rpc_error(request_id: Any, code: int, message: str, *, status: int = 200,
               headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        headers=headers or {},
        content={
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        },
    )


def _rpc_result(request_id: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse(content={"jsonrpc": "2.0", "id": request_id, "result": result})


def _tool_error(detail: str, *, retry_after: int | None = None) -> dict[str, Any]:
    structured: dict[str, Any] = {"error": detail}
    if retry_after is not None:
        structured["retry_after"] = retry_after
    return {
        "content": [{"type": "text", "text": f"Error: {detail}"}],
        "structuredContent": structured,
        "isError": True,
    }


def _tool_result(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": False,
    }


def _call_tool(
    db: Session, principal: svc.TokenPrincipal, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    if name == "myglico_me":
        _McpMeArgs.model_validate(arguments)
        return svc.me_payload(principal)
    if name == "myglico_register_glucose":
        parsed = GlucoseRegisterPayload.model_validate(arguments)
        return svc.register_glucose(
            db,
            principal,
            glucose_mg_dl=parsed.glucose_mg_dl,
            measured_at=parsed.measured_at,
            user_confirmed=parsed.user_confirmed,
            idempotency_key=parsed.idempotency_key,
            context_label=parsed.context_label,
            notes=parsed.notes,
            source=parsed.source,
        )
    if name == "myglico_list_glucose_readings":
        parsed_list = _McpListArgs.model_validate(arguments)
        return svc.list_readings(
            db, principal,
            preset=parsed_list.preset,
            start_date=parsed_list.start_date,
            end_date=parsed_list.end_date,
            limit=parsed_list.limit,
        )
    if name == "myglico_glucose_summary":
        parsed_period = _McpPeriodArgs.model_validate(arguments)
        return svc.glucose_summary(
            db, principal,
            preset=parsed_period.preset,
            start_date=parsed_period.start_date,
            end_date=parsed_period.end_date,
        )
    if name == "myglico_report_pdf":
        parsed_report = _McpReportArgs.model_validate(arguments)
        return svc.report_download_info(
            db, principal,
            preset=parsed_report.preset,
            start_date=parsed_report.start_date,
            end_date=parsed_report.end_date,
            lang=parsed_report.lang,
        )
    raise HTTPException(status_code=404, detail="unknown_tool")


@router.get("/api/mcp")
def mcp_get() -> JSONResponse:
    return JSONResponse(
        status_code=405,
        headers={"Allow": "POST"},
        content={
            "detail": "Use POST /api/mcp with JSON-RPC 2.0 and an Authorization: Bearer <token> header.",
            "discovery": "/api/integration/discovery",
        },
    )


@router.post("/api/mcp")
async def mcp_post(request: Request, db: Session = Depends(get_db)) -> Response:
    try:
        payload = await request.json()
    except Exception:
        return _rpc_error(None, -32700, "Parse error", status=400)
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" \
            or not isinstance(payload.get("method"), str):
        request_id = payload.get("id") if isinstance(payload, dict) else None
        return _rpc_error(request_id, -32600, "Invalid Request", status=400)

    method = payload["method"]
    request_id = payload.get("id")
    is_notification = "id" not in payload
    try:
        origin = request.headers.get("origin")
        if origin and not is_same_origin(request, origin):
            return _rpc_error(request_id, -32600, "Invalid Origin", status=403)

        params = payload.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _rpc_error(request_id, -32602, "Invalid params")

        try:
            principal = svc.resolve_token(request, db)
        except HTTPException as exc:
            headers = dict(exc.headers or {})
            return _rpc_error(
                request_id, -32001, str(exc.detail), status=exc.status_code, headers=headers
            )

        if is_notification:
            # notifications/initialized and any other notification: no response body.
            return Response(status_code=202)

        if method == "initialize":
            requested = params.get("protocolVersion")
            protocol = requested if requested in MCP_SUPPORTED_PROTOCOLS else MCP_DEFAULT_PROTOCOL
            response = _rpc_result(request_id, {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "myglico", "title": "MyGlico", "version": "1.0.0"},
                "instructions": (
                    "MyGlico glucose log for the token owner. Always show an extracted "
                    "reading (value, time, context) to the user and get explicit "
                    "confirmation before calling myglico_register_glucose. Health data: "
                    "only ever show it to the account owner."
                ),
            })
            response.headers["MCP-Protocol-Version"] = protocol
            return response
        if method == "ping":
            return _rpc_result(request_id, {})
        if method == "tools/list":
            return _rpc_result(request_id, {"tools": MCP_TOOLS})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(name, str) or not isinstance(arguments, dict):
                return _rpc_error(request_id, -32602, "Invalid params")
            if name not in {tool["name"] for tool in MCP_TOOLS}:
                return _rpc_error(request_id, -32602, f"Unknown tool: {name}")
            try:
                result = _call_tool(db, principal, name, arguments)
            except ValidationError:
                return _rpc_error(request_id, -32602, "Invalid params")
            except HTTPException as exc:
                db.rollback()
                retry_after = None
                if exc.status_code == 429 and exc.headers:
                    raw_retry = exc.headers.get("Retry-After") or exc.headers.get("retry-after")
                    if raw_retry is not None and str(raw_retry).isdigit():
                        retry_after = int(raw_retry)
                return _rpc_result(request_id, _tool_error(str(exc.detail), retry_after=retry_after))
            return _rpc_result(request_id, _tool_result(result))
        return _rpc_error(request_id, -32601, f"Method not found: {method}")
    except Exception:
        db.rollback()
        return _rpc_error(request_id, -32603, "Internal error", status=500)
