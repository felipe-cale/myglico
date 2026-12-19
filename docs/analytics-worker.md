# Analytics deployment

The `myglico` Vercel project serves the web app and lightweight API. A second
project, `myglico-analytics`, uses the **same GitHub repository and `main`
production branch**, with Root Directory `deploy/analytics`. Keep the setting
that includes source files outside the Root Directory enabled. `build.py`
copies the shared `app/` source into the worker bundle. No second copy is
maintained in Git. The root API requirements remain unchanged.

## UptimeRobot

Create an HTTP(s) monitor with:

- URL: `https://myglico-analytics.vercel.app/health`
- Method: `GET`
- Interval: five minutes
- Expected status: `200`
- Authentication: none

`/health` responds immediately and dispatches a private Python invocation with
Vercel's `waitUntil`. A successful health response confirms dispatch, not that
every analysis succeeded. Check the worker's Vercel runtime logs for processing
results and failures. `/live` is a passive liveness endpoint and never dispatches.
No patient data or identifiers are returned by these endpoints.

The private `POST /api/run` endpoint requires `Authorization: Bearer <CRON_SECRET>`.
Only the dispatch function needs this value. Do not put it in UptimeRobot.

## Processing

The Python worker acquires a MySQL `GET_LOCK` on a dedicated connection. All
instances and deployments on that database server share the lock. A second
invocation returns `busy` without recomputing. The lock is released when the
connection closes, including after an invocation is terminated. SQLite only
supports a local, single-process lock and is intended for local validation.

There is also a four-minute cooldown after the most recent processing attempt,
recorded in the existing outbox. Repeated public pings cannot repeatedly start
ML calculations. An invocation with no pending jobs performs no ML work.

Each batch processes at most 100 patients and stops starting another patient
after 220 seconds. Vercel's hard duration is 300 seconds. Pending work remains
for the next ping. Each patient's full history is recomputed so KMeans has at
least three daily observations and Isolation Forest has at least five. Small
histories keep the existing behavior and omit unsupported classifications.

Jobs are claimed with `worker_claimed`, independently of the API's pending-job
coalescing. A reading entered during processing creates a new pending job and
remains stale until its next analysis. Completed jobs, indicators, metrics and
database provenance are committed by the existing analytics pipeline. Failed
jobs return to pending. Claims left by a terminated invocation are recovered
under the exclusive lock. Historical indicators and investigation origins are
preserved. No schema migration is needed.

## Environment and deployment

Only the worker's **Production** environment receives database credentials.
Preview deployments must not share the production database or secrets.

Configure these values to match the main project's Production environment:

- `MYGLICO_DATABASE_URL`
- `MYGLICO_ENCRYPTION_KEY_V1` and any other active/retained key versions
- `MYGLICO_ACTIVE_ENCRYPTION_KEY_VERSION`, if set
- `MYGLICO_LOOKUP_HMAC_KEY`
- Any customized glycemic threshold settings used by the main app

Existing Vercel Secrets cannot be read back through the dashboard, CLI or API.
Use the original values from the operator's secret store, or existing shared
team variables linked to both projects. Do not copy the API's encrypted value
or the `[SENSITIVE]` placeholder produced by `vercel env pull`. `/health`
returns `503` until the required environment values have valid formats.

Worker-only configuration:

- `CRON_SECRET`: an independent random dispatch secret
- `MYGLICO_ANALYTICS_ORIGIN=https://myglico-analytics.vercel.app`
- `MYGLICO_BOOTSTRAP_ON_EMPTY=false`
- `MYGLICO_NOTIFICATION_DISPATCHER=off`
- `MYGLICO_APP_ENV=production`
- `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1`
- `VERCEL_SUPPORT_LARGE_FUNCTIONS=1` if needed for the dependency bundle.
  this requires an eligible project with Fluid compute/Active CPU enabled.

Keep the worker in the same region as the primary API/database. Its own
requirements include only the libraries used by the analysis runtime, without
import tooling, plotting packages, the dataset or frontend assets.

Connect `myglico-analytics` to `felipe-cale/myglico`, production branch `main`.
Every subsequent production deployment builds `deploy/analytics/vercel.json`.
For a manual CLI deployment, run from the repository root with that Vercel
project linked, then `vercel --prod`. Do not change the main project's Root
Directory, requirements or project association.

UptimeRobot's polling replaces the once-daily native Hobby Cron. Ordinary
function invocation, memory and CPU quotas still apply. This does not provide
unlimited compute. The monitor itself must be configured in UptimeRobot.
