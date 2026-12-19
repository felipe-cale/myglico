"""Private serverless entrypoint; never imports the frontend/API application."""

import os
import secrets

from fastapi import FastAPI, Header, HTTPException


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/live")
def live():
    return {"status": "ok", "service": "myglico-analytics"}


@app.get("/api/run")
@app.post("/api/run")
def run(authorization: str | None = Header(default=None)):
    secret = os.environ.get("CRON_SECRET")
    if not secret:
        raise HTTPException(status_code=503, detail="Worker is not configured")
    if not authorization or not secrets.compare_digest(authorization.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")
    from app.services.analytics_worker import run_batch

    try:
        result = run_batch(min_interval_seconds=240)
    except Exception:
        raise HTTPException(status_code=503, detail="Analytics worker unavailable") from None
    if result["patients_failed"]:
        # Vercel records the failure; the pending rows are retried next time.
        from fastapi.responses import JSONResponse

        return JSONResponse(result, status_code=503)
    return result
