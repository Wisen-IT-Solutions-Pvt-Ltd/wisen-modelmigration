"""Background job execution.

Idempotency has three layers:

1. a job is created once per idempotency key (the API derives it from the run ID);
2. the worker *claims* a job atomically before running it, so duplicate deliveries do not run
   it twice concurrently;
3. evaluation requests are checkpointed in ``provider_responses``: a retried job reuses every
   completed provider response, and a run that is already sealed is never re-executed.

Worker retries (infrastructure failures) are distinct from evaluation repetitions, which are part
of the run definition. Cancellation is cooperative and checked between provider requests.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import OperationalError

from ..exceptions import (
    BudgetExceededError,
    ConfigurationError,
    DatasetError,
    LiveModeNotAuthorizedError,
    MigrationError,
    NotFoundError,
    UnsupportedComparisonError,
    ValidationError,
)

if TYPE_CHECKING:
    from ..platform import Platform

log = logging.getLogger("wisen_modelmigration.worker")
_platform: Platform | None = None

PERMANENT = (
    NotFoundError,
    ValidationError,
    ConfigurationError,
    DatasetError,
    LiveModeNotAuthorizedError,
    UnsupportedComparisonError,
    BudgetExceededError,
)


def _project(platform: Platform, project_id: int) -> Any:
    project = platform.accounts.get_project(project_id)
    if project is None:
        raise NotFoundError("project no longer exists")
    return project


def execute_job(platform: Platform, job_id: str, *, raise_retryable: bool = True) -> str | None:
    job = platform.jobs.claim(job_id)
    if job is None:
        log.info("job not claimed (done, cancelled or exhausted)", extra={"job_id": job_id})
        return None
    started = time.perf_counter()
    params = job.params
    try:
        if job.kind == "retention":
            result_ref: str | None = str(platform.purge())
        else:
            assert job.project_id is not None
            project = _project(platform, job.project_id)
            if job.kind == "evaluation":
                result_ref = platform.run_evaluation(project, params["run_id"], job_id=job_id)
                if platform.jobs.is_cancel_requested(job_id):
                    platform.jobs.mark_cancelled(job_id)
                    return None
            elif job.kind == "comparison":
                result_ref = platform.run_comparison(
                    project,
                    params["baseline_run_id"],
                    params["candidate_run_id"],
                    side=params.get("side", "target"),
                    allow_dataset_change=bool(params.get("allow_dataset_change")),
                    actor=params.get("actor"),
                )
            else:
                raise ValidationError(f"unknown job kind {job.kind}")
        platform.jobs.succeed(job_id, result_ref)
        log.info(
            "job succeeded",
            extra={
                "job_id": job_id,
                "kind": job.kind,
                "attempt": job.attempts,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return result_ref
    except PERMANENT as exc:
        platform.jobs.fail(job_id, exc.code, str(exc)[:300], retryable=False)
        if job.kind == "evaluation" and job.project_id is not None:
            platform.store.mark_run_failed(job.project_id, params["run_id"], exc.code)
        log.warning("job failed", extra={"job_id": job_id, "kind": job.kind, "error": exc.code})
        return None
    except (OperationalError, ConnectionError, TimeoutError) as exc:
        status = platform.jobs.fail(job_id, "transient_error", type(exc).__name__, retryable=True)
        log.error("job failed (transient)", extra={"job_id": job_id, "kind": job.kind, "status": status})
        if status == "failed" and job.kind == "evaluation" and job.project_id is not None:
            platform.store.mark_run_failed(job.project_id, params["run_id"], "transient_error")
        if status == "retrying" and raise_retryable:
            raise
        return None
    except MigrationError as exc:
        platform.jobs.fail(job_id, exc.code, type(exc).__name__, retryable=False)
        if job.kind == "evaluation" and job.project_id is not None:
            platform.store.mark_run_failed(job.project_id, params["run_id"], exc.code)
        return None
    except Exception as exc:  # noqa: BLE001
        status = platform.jobs.fail(job_id, "internal_error", type(exc).__name__, retryable=True)
        log.error("job failed (unexpected)", extra={"job_id": job_id, "kind": job.kind, "exc_type": type(exc).__name__})
        if status == "failed" and job.kind == "evaluation" and job.project_id is not None:
            platform.store.mark_run_failed(job.project_id, params["run_id"], "internal_error")
        if status == "retrying" and raise_retryable:
            raise
        return None


def run_job(job_id: str) -> str | None:
    """RQ entry point. Builds the platform from environment settings once per process."""
    global _platform
    if _platform is None:
        from ..platform import Platform
        from ..settings import Settings
        from .queue import SyncQueue

        settings = Settings.from_env()
        _platform = Platform.create(settings, queue=object())
        _platform.queue = SyncQueue(_platform)
    return execute_job(_platform, job_id, raise_retryable=True)
