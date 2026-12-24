"""Background jobs: claiming, idempotency, retries, cancellation and Redis delivery."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import an_text, config, dataset, oa_text, rec, recordings

from wisen_modelmigration.platform import Platform
from wisen_modelmigration.settings import Settings
from wisen_modelmigration.storage.database import Database
from wisen_modelmigration.workers.queue import RQQueue, SyncQueue, ThreadQueue
from wisen_modelmigration.workers.tasks import execute_job

SECRET = "w" * 48
CASES = [{"id": "c1", "input": "x", "expected_output": "ok"}, {"id": "c2", "input": "x", "expected_output": "ok"}]


@pytest.fixture
def platform(any_db_url: str) -> Any:
    settings = Settings.from_env({}, secret_key=SECRET, database_url=any_db_url, env="test")
    db = Database(any_db_url)
    db.upgrade()
    p = Platform.create(settings, db=db, queue=object())
    p.queue = SyncQueue(p)
    yield p
    db.dispose()


def _queued_run(platform: Platform) -> tuple[int, str, str]:
    org = platform.accounts.create_organization("o", "o")
    project = platform.accounts.create_project(org, "p", "p")
    mig = platform.store.create_migration(project.id, config())
    ds = platform.store.save_dataset(project.id, dataset(*CASES))
    entries = [
        rec(c["id"], s, oa_text("ok") if s == "source" else an_text("ok")) for c in CASES for s in ("source", "target")
    ]
    params = {"mode": "offline", "recordings": recordings(entries).model_dump(mode="json")}
    run = platform.store.create_run(
        project.id, mig.migration_id, ds.dataset_id, mode="offline", params=params, created_by=None
    )
    job, created = platform.jobs.create(
        project.id, "evaluation", platform.jobs.idempotency_key("evaluation", run.run_id), {"run_id": run.run_id}
    )
    assert created
    return project.id, run.run_id, job.job_id


def test_job_runs_once_and_duplicates_are_ignored(platform: Platform) -> None:
    pid, run_id, job_id = _queued_run(platform)
    assert execute_job(platform, job_id) == run_id
    assert execute_job(platform, job_id) is None  # repeated delivery: not claimed again
    _, created = platform.jobs.create(
        pid, "evaluation", platform.jobs.idempotency_key("evaluation", run_id), {"run_id": run_id}
    )
    assert not created
    assert platform.store.get_run(pid, run_id).sealed


def test_sealed_run_is_never_reexecuted(platform: Platform) -> None:
    pid, run_id, job_id = _queued_run(platform)
    execute_job(platform, job_id)
    digest = platform.store.get_run(pid, run_id).digest
    second, _ = platform.jobs.create(pid, "evaluation", "manual-retry", {"run_id": run_id})
    assert execute_job(platform, second.job_id) == run_id
    assert platform.store.get_run(pid, run_id).digest == digest


def test_permanent_failure_marks_run_failed(platform: Platform) -> None:
    pid, run_id, _ = _queued_run(platform)
    job, _ = platform.jobs.create(pid, "evaluation", "bad", {"run_id": run_id})
    platform.store.mark_run_started(pid, run_id)
    with platform.db.session() as s:
        from sqlalchemy import update

        from wisen_modelmigration.storage.orm import EvaluationRunRow

        s.execute(update(EvaluationRunRow).where(EvaluationRunRow.run_id == run_id).values(params={"mode": "offline"}))
    assert execute_job(platform, job.job_id) is None
    assert platform.jobs.get(job.job_id).status == "failed"
    assert platform.store.get_run(pid, run_id).status == "failed"


def test_transient_failure_retries_then_succeeds(platform: Platform, monkeypatch: pytest.MonkeyPatch) -> None:
    pid, run_id, job_id = _queued_run(platform)
    calls = {"n": 0}
    original = platform.run_evaluation

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("db went away")
        return original(*args, **kwargs)

    monkeypatch.setattr(platform, "run_evaluation", flaky)
    with pytest.raises(ConnectionError):
        execute_job(platform, job_id, raise_retryable=True)
    assert platform.jobs.get(job_id).status == "retrying"
    assert execute_job(platform, job_id) == run_id
    assert platform.jobs.get(job_id).attempts == 2


def test_cancel_before_start(platform: Platform) -> None:
    pid, run_id, job_id = _queued_run(platform)
    job = platform.jobs.request_cancel(job_id, pid)
    assert job.status == "cancelled"
    assert execute_job(platform, job_id) is None


def test_thread_queue_runs_jobs(platform: Platform) -> None:
    pid, run_id, job_id = _queued_run(platform)
    queue = ThreadQueue(platform, workers=1)
    queue.enqueue(job_id)
    queue.shutdown()
    assert platform.jobs.get(job_id).status == "succeeded"


def test_rq_queue_with_fakeredis(platform: Platform, monkeypatch: pytest.MonkeyPatch) -> None:
    fakeredis = pytest.importorskip("fakeredis")
    pytest.importorskip("rq")
    from rq import SimpleWorker

    import wisen_modelmigration.workers.tasks as tasks

    conn = fakeredis.FakeStrictRedis()
    queue = RQQueue("redis://unused", "test", job_timeout=60, max_attempts=2, connection=conn)
    assert queue.ping()
    pid, run_id, job_id = _queued_run(platform)
    monkeypatch.setattr(tasks, "_platform", platform)
    queue.enqueue(job_id)
    queue.enqueue(job_id)  # duplicate delivery
    SimpleWorker([queue.queue], connection=conn).work(burst=True)
    assert platform.jobs.get(job_id).status == "succeeded"
    assert platform.store.get_run(pid, run_id).sealed
