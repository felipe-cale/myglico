"""Bounded analytics batches sharing the API's database and provenance chain."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import logging
from threading import Lock
import time

from sqlalchemy import func, select, text, update

from app.db.session import SessionLocal, engine
from app.models.entities import AnalysisOutbox, DailyMetricsCurrent
from app.services.analytics import compute_analytics


logger = logging.getLogger(__name__)
_local_lock = Lock()
CLAIMED = "worker_claimed"


@contextmanager
def _execution_lock():
    # A dedicated connection keeps the MySQL advisory lock across the commits
    # inside compute_analytics. Concurrent invocations return without doing work.
    if engine.dialect.name == "mysql":
        with engine.connect() as connection:
            acquired = connection.scalar(text("SELECT GET_LOCK('myglico:analytics-worker', 0)")) == 1
            try:
                yield acquired
            finally:
                if acquired:
                    connection.execute(text("SELECT RELEASE_LOCK('myglico:analytics-worker')"))
    elif engine.dialect.name == "sqlite":
        # SQLite is for local, single-process validation only.
        acquired = _local_lock.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                _local_lock.release()
    else:
        raise RuntimeError("Analytics worker requires MySQL or local SQLite")


def run_batch(
    *, max_patients: int = 100, budget_seconds: float = 220, min_interval_seconds: float = 0,
) -> dict[str, object]:
    started = time.monotonic()
    result: dict[str, object] = {"status": "completed", "patients_completed": 0, "patients_failed": 0}
    with _execution_lock() as acquired:
        if not acquired:
            return {**result, "status": "busy"}
        with SessionLocal() as db:
            latest_attempt = db.scalar(select(func.max(AnalysisOutbox.processed_at)).where(
                AnalysisOutbox.attempts > 0,
            ))
            if latest_attempt and (datetime.utcnow() - latest_attempt).total_seconds() < min_interval_seconds:
                return {**result, "status": "cooldown"}
            # With the exclusive lock, any old claim belongs to a terminated run.
            db.execute(update(AnalysisOutbox).where(AnalysisOutbox.status == CLAIMED).values(status="pending"))
            db.commit()
            patients = list(db.scalars(
                select(AnalysisOutbox.patient_id)
                .where(AnalysisOutbox.status == "pending")
                .group_by(AnalysisOutbox.patient_id)
                .order_by(func.min(AnalysisOutbox.created_at), AnalysisOutbox.patient_id)
                .limit(max_patients)
            ))
        for patient_id in patients:
            if time.monotonic() - started >= budget_seconds:
                result["status"] = "partial"
                break
            with SessionLocal() as db:
                jobs = list(db.scalars(select(AnalysisOutbox).where(
                    AnalysisOutbox.patient_id == patient_id, AnalysisOutbox.status == "pending",
                )))
                job_ids = [job.id for job in jobs]
                if not job_ids:
                    continue
                for job in jobs:
                    # The live API coalesces pending/processing rows. A separate
                    # claim status lets a concurrent reading enqueue another job.
                    job.status = CLAIMED
                    job.attempts += 1
                    job.processed_at = datetime.utcnow()
                db.commit()
                try:
                    # Both algorithms need the patient's history: a one-day job
                    # alone never meets their minimum of three/five days.
                    compute_analytics(db, patient_id=patient_id, trigger_type="analytics_worker", outbox_ids=job_ids)
                    result["patients_completed"] += 1
                except Exception as exc:
                    db.rollback()
                    db.execute(update(AnalysisOutbox).where(
                        AnalysisOutbox.id.in_(job_ids), AnalysisOutbox.status == CLAIMED,
                    ).values(status="pending"))
                    db.commit()
                    result["patients_failed"] += 1
                    # Avoid logging exception text, SQL parameters or clinical data.
                    logger.error("Analytics patient batch failed (%s)", type(exc).__name__)
                finally:
                    # A reading committed during computation must stay stale and
                    # queued, even if the summary just overwrote its freshness.
                    outstanding = list(db.scalars(select(AnalysisOutbox).where(
                        AnalysisOutbox.patient_id == patient_id,
                        AnalysisOutbox.status == "pending",
                    )))
                    for job in outstanding:
                        db.execute(update(DailyMetricsCurrent).where(
                            DailyMetricsCurrent.patient_id == patient_id,
                            DailyMetricsCurrent.metric_date >= job.start_date,
                            DailyMetricsCurrent.metric_date <= job.end_date,
                        ).values(freshness_status="stale", updated_at=datetime.utcnow()))
                    db.commit()
        with SessionLocal() as db:
            result["pending_jobs"] = db.scalar(select(func.count()).select_from(AnalysisOutbox).where(
                AnalysisOutbox.status == "pending",
            ))
        if result["patients_failed"]:
            result["status"] = "partial"
        elif result["pending_jobs"]:
            result["status"] = "partial"
    return result
