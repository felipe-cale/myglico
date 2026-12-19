from datetime import date, datetime, timedelta

from sqlalchemy import select
from starlette.testclient import TestClient


def _queued_patient(world):
    from app.db.session import SessionLocal
    from app.models.entities import AnalysisOutbox, GlucoseRecord

    patient = world.patient()
    with SessionLocal() as db:
        for offset, value in enumerate([90, 100, 110, 120, 130, 450]):
            db.add(GlucoseRecord(
                patient_id=patient.id, measured_at=datetime(2026, 10, 1, 15) + timedelta(days=offset),
                glucose_mg_dl=value, context_label="unspecified",
            ))
        job = AnalysisOutbox(patient_id=patient.id, start_date=date(2026, 10, 6),
                             end_date=date(2026, 10, 6), trigger_type="test")
        db.add(job)
        db.commit()
        return patient, job.id


def test_worker_health_requires_secret_before_processing(monkeypatch):
    from app.analytics_worker import app

    with TestClient(app) as client:
        monkeypatch.delenv("CRON_SECRET", raising=False)
        assert client.get("/api/run").status_code == 503
        monkeypatch.setenv("CRON_SECRET", "test-secret")
        assert client.get("/api/run").status_code == 401
        assert client.get("/api/run", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/live").status_code == 200


def test_worker_full_history_results_and_idle_ping(world, monkeypatch):
    from app.analytics_worker import app
    from app.db.session import SessionLocal
    from app.models.entities import AnalysisOutbox, DailyIndicator, DailyMetricsCurrent, AnalysisRun, ProvenanceEvent
    from app.services import analytics_worker as worker

    original = worker.run_batch
    monkeypatch.setattr(worker, "run_batch", lambda **kwargs: original(min_interval_seconds=0))

    patient, job_id = _queued_patient(world)
    monkeypatch.setenv("CRON_SECRET", "test-secret")
    with TestClient(app) as client:
        response = client.get("/api/run", headers={"Authorization": "Bearer test-secret"})
        assert response.status_code == 200, response.text
        assert response.json()["patients_completed"] >= 1
        idle = client.get("/api/run", headers={"Authorization": "Bearer test-secret"})
        assert idle.json()["patients_completed"] == 0
    with SessionLocal() as db:
        assert db.get(AnalysisOutbox, job_id).status == "completed"
        run = db.scalar(select(AnalysisRun).where(AnalysisRun.patient_id == patient.id))
        rows = list(db.scalars(select(DailyIndicator).where(DailyIndicator.analysis_run_id == run.id)))
        assert len(rows) == 6
        assert all(row.cluster_label is not None and row.anomaly_score is not None for row in rows)
        assert any(row.anomaly_flag for row in rows)
        assert db.scalar(select(ProvenanceEvent).where(ProvenanceEvent.entity_id == run.id))
        metrics = list(db.scalars(select(DailyMetricsCurrent).where(DailyMetricsCurrent.patient_id == patient.id)))
        assert len(metrics) == 6 and all(row.freshness_status == "fresh" for row in metrics)


def test_worker_busy_ping_does_not_start_another_run(world, monkeypatch):
    from contextlib import contextmanager
    from app.services import analytics_worker as worker

    @contextmanager
    def busy():
        yield False

    monkeypatch.setattr(worker, "_execution_lock", busy)
    assert worker.run_batch()["status"] == "busy"


def test_worker_failure_is_retried_and_old_claim_is_recovered(world, monkeypatch):
    from app.db.session import SessionLocal
    from app.models.entities import AnalysisOutbox
    from app.services import analytics_worker as worker

    patient, job_id = _queued_patient(world)
    with SessionLocal() as db:
        db.get(AnalysisOutbox, job_id).status = worker.CLAIMED
        db.commit()
    original = worker.compute_analytics

    def fail(*args, **kwargs):
        raise RuntimeError("do not log clinical values")

    monkeypatch.setattr(worker, "compute_analytics", fail)
    assert worker.run_batch()["patients_failed"] >= 1
    with SessionLocal() as db:
        job = db.get(AnalysisOutbox, job_id)
        assert job.status == "pending" and job.attempts == 1
    monkeypatch.setattr(worker, "compute_analytics", original)
    assert worker.run_batch()["patients_completed"] >= 1


def test_worker_concurrent_reading_remains_queued(world, monkeypatch):
    from app.db.session import SessionLocal
    from app.models.entities import AnalysisOutbox, DailyMetricsCurrent
    from app.services import analytics_worker as worker
    from app.services.analysis_queue import mark_analysis_pending

    patient, job_id = _queued_patient(world)
    original = worker.compute_analytics

    def enqueue_during_run(db, **kwargs):
        # The main API sees a worker claim and creates another pending item.
        with SessionLocal() as other:
            mark_analysis_pending(other, patient.id, date(2026, 10, 6), "manual_entry")
            other.commit()
        return original(db, **kwargs)

    monkeypatch.setattr(worker, "compute_analytics", enqueue_during_run)
    worker.run_batch()
    with SessionLocal() as db:
        jobs = list(db.scalars(select(AnalysisOutbox).where(AnalysisOutbox.patient_id == patient.id)))
        assert sorted(job.status for job in jobs) == ["completed", "pending"]
        metric = db.scalar(select(DailyMetricsCurrent).where(
            DailyMetricsCurrent.patient_id == patient.id,
            DailyMetricsCurrent.metric_date == date(2026, 10, 6),
        ))
        assert metric.freshness_status == "stale"
    monkeypatch.setattr(worker, "compute_analytics", original)
    worker.run_batch()


def test_worker_budget_leaves_work_pending(world):
    from app.services.analytics_worker import run_batch

    _queued_patient(world)
    result = run_batch(budget_seconds=0)
    assert result["patients_completed"] == 0 and result["pending_jobs"] > 0


def test_worker_database_lock_and_persistent_cooldown(world):
    from app.db.session import SessionLocal
    from app.models.entities import AnalysisOutbox
    from app.services.analytics_worker import _execution_lock, run_batch

    _patient, job_id = _queued_patient(world)
    with _execution_lock() as acquired:
        assert acquired
        assert run_batch()["status"] == "busy"
    run_batch()
    with SessionLocal() as db:
        assert db.get(AnalysisOutbox, job_id).status == "completed"
    assert run_batch(min_interval_seconds=240)["status"] == "cooldown"
