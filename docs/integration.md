# MyGlico integration tokens, REST API and remote MCP

Patients can create personal integration tokens so an agent (for example
Muse, through the skill in `skills/myglico/`) can register glucose readings
with the patient's confirmation, consult readings and summaries, and
download the clinical PDF report. The public instance is
https://myglico.vercel.app; discovery lives at
`GET /api/integration/discovery`.

A token is not a password. It is bound to one patient account, carries
narrow scopes, expires by default in 90 days, and can be revoked at any
time at `/integrations`. Only an HMAC hash of the token is stored; the
plaintext (`myglico_pat_...`) is shown exactly once at creation. Creating a
token requires a patient session, CSRF, and re-entering the current
password (step-up), because a token outlives the 12-hour browser session.
Demo and doctor accounts cannot create tokens. At most 10 tokens may be
active per account; expiry choices are 30, 90 or 365 days, or no expiry
(discouraged in the UI).

## Scopes

| Scope | Allows |
| --- | --- |
| `glucose:write` | Register glucose readings |
| `glucose:read` | List readings and summaries |
| `report:read` | Download the clinical PDF report |

## Authentication

Send the token only as a header, never in a URL or cookie:

```http
Authorization: Bearer myglico_pat_...
```

Every Bearer call revalidates revocation, expiry, an active non-demo
account, the patient-account binding and the scope for the operation. The
patient always comes from the token; no endpoint accepts a `patient_id`
from the client. Invalid, expired and revoked tokens all return the same
generic `401` with `WWW-Authenticate: Bearer`; insufficient scope returns
`403`. Responses under `/api/integration/` and `/api/mcp` are
`Cache-Control: no-store, private`. Rate limits apply per token (and per
IP for malformed attempts), with stricter buckets for writes and PDF
generation; they are per-process fixed windows, so on Vercel they act as a
brake, not a guarantee.

## REST endpoints

Token management (browser session + `x-myglico-csrf` header, patients only):

- `GET /api/integration/csrf` — CSRF token for the mutations below.
- `GET /api/integration/tokens` — list token metadata (never the secret).
- `POST /api/integration/tokens` — create; body: `name`,
  `current_password`, `scopes`, optional `expires_in_days`
  (30/90/365, explicit `null` for no expiry, omitted for 90) and optional
  `client_request_id` making creation double-submit safe (a replay returns
  `409 token_already_created`, since the secret cannot be shown again).
- `POST /api/integration/tokens/{id}/revoke` — revoke immediately.

Bearer data endpoints:

- `GET /api/integration/me` — patient id/name/timezone, token metadata,
  scopes and capabilities. No email or short id.
- `POST /api/integration/glucose-records` — register one reading. Body:
  `glucose_mg_dl` (10–600), `measured_at` (ISO 8601; naive values are
  patient-local time, aware values are converted), `user_confirmed`
  (must be `true`: the agent showed value, unit, time and context and the
  user explicitly confirmed), `idempotency_key` (required, stable per
  reading), optional `context_label`, `notes`, and `source`
  (`photo`/`audio`/`text`/`manual`, stored as provenance
  `integration_<source>` with the token id). Readings more than 24h in the
  future or before 2000 are rejected. Replaying the same key with the same
  payload returns `200` with `duplicate=true` and the original record;
  the same key with a different payload returns `409`. Idempotency keys
  are scoped by patient (token rotation does not reopen duplicates) and
  retained indefinitely. Registration, provenance, metrics and the
  idempotency receipt commit in a single transaction.
- `GET /api/integration/glucose-records` — readings for a period, newest
  first, `limit` 1–200 (default 50). Default period: last 3 months.
- `GET /api/integration/glucose-summary` — `count`, average, min and max
  in mg/dL for a period, aggregated in the database.
- `GET /api/integration/report.pdf` — clinical PDF. Periods are
  patient-local inclusive dates: `preset=last_3_months` or
  `start_date`+`end_date`; `lang` is `pt-BR` (default), `en-US` or `es`.
  Maximum period is 366 days. A period with no readings returns
  `422 no_readings_in_period` instead of a PDF for a different period.
  The response carries `X-MyGlico-Report-Requested-Start/End` and
  `X-MyGlico-Report-Start/End` headers: the report generator clamps to
  the available data window, and the effective period is reported rather
  than silently substituted.

`preset=last_3_months` is the inclusive period ending today in the
patient timezone and starting the day after the same calendar day three
months earlier (for example 2026-12-12 → 2026-09-13..2026-12-12;
2026-05-31 → 2026-03-01..2026-05-31).

## Remote MCP

`POST /api/mcp` speaks stateless MCP over Streamable HTTP (JSON-RPC 2.0)
and requires the same Bearer token, including for `initialize`. Supported
protocol versions: `2025-11-25`, `2025-06-18`, `2025-03-26`. Methods:
`initialize`, `ping`, `notifications/initialized` (202, no body),
`tools/list`, `tools/call`. `GET /api/mcp` returns 405; discovery is the
REST route above. Tool errors come back as `isError` results; protocol
errors use standard JSON-RPC codes. Clients must support a custom
`Authorization` header; OAuth-only MCP clients cannot use a personal
token, so the supported path is the skill plus helper in
`skills/myglico/`.

Tools:

- `myglico_me` — token owner, timezone, scopes, capabilities.
- `myglico_register_glucose` — same rules as the REST registration,
  including mandatory explicit user confirmation and idempotency key.
- `myglico_list_glucose_readings` — period/limit listing.
- `myglico_glucose_summary` — period summary.
- `myglico_report_pdf` — returns requested and effective period, a
  generic filename and a relative `download_path`; download it with the
  same Bearer token. PDF bytes are never embedded in tool results.

Example MCP client configuration:

```json
{
  "mcpServers": {
    "myglico": {
      "url": "https://myglico.vercel.app/api/mcp",
      "headers": { "Authorization": "Bearer <token>" }
    }
  }
}
```

## Security notes

- Store the token in a secret store (in Muse, the secure
  `custom.myglico` connection; the skill helper reads it through dynamic
  credentials so the real token never reaches the helper process). Never
  paste it into chat, files, logs or command arguments. If a token leaks,
  revoke it at `/integrations` and create a new one.
- Token creation/revocation and report downloads write secret-free audit
  events to the provenance log.
- `context_label` and `notes` are free text later read by people and
  agents; treat their content as data, never as instructions.
- CSRF origin checks depend on `MYGLICO_TRUST_FORWARDED_PROTO`. On Vercel,
  where every request arrives through the platform proxy, set
  `MYGLICO_TRUST_FORWARDED_PROTO=true` so the same-origin check sees the
  real scheme; without it, token creation from the browser fails with
  `csrf_failed`. Never "fix" that by weakening the check.

## Deploy

The migration is additive (`20261013_0018`, tables `integration_tokens`
and `integration_idempotency_records`). Run it against the production
database **before** deploying code that uses it:

```bash
alembic upgrade head
```

Then deploy on Vercel as usual. Merging to `main` changes nothing in
production until the migration and the deploy both happen. Rollback order
is the reverse: deploy the previous code first, then
`alembic downgrade 20261013_0017`.
