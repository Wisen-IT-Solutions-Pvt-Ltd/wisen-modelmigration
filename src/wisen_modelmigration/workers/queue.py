"""Job queues.

* :class:`RQQueue` - Redis-backed (RQ), used whenever ``WMM_REDIS_URL`` is set. Retries with
  backoff and a per-job timeout; concurrency is bounded by the number of worker processes.
* :class:`ThreadQueue` - bounded in-process thread pool for single-node servers without Redis.
* :class:`SyncQueue` - runs jobs immediately in the caller (tests, CLI).

The queue carries only job IDs. Job state lives in the ``jobs`` table and request state in the
``provider_responses`` ledger, which is what makes retries idempotent: a retried evaluation job
reuses every provider response that was already completed instead of paying for it again.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from ..platform import Platform
    from ..settings import Settings

log = logging.getLogger("wisen_modelmigration.queue")


class JobQueue(Protocol):
    name: str

    def enqueue(self, job_id: str) -> None: ...

    def ping(self) -> bool: ...


class SyncQueue:
    name = "sync"

    def __init__(self, platform: Platform) -> None:
        self.platform = platform

    def enqueue(self, job_id: str) -> None:
        from .tasks import execute_job

        execute_job(self.platform, job_id, raise_retryable=False)

    def ping(self) -> bool:
        return True


class ThreadQueue:
    name = "thread"

    def __init__(self, platform: Platform, workers: int = 2) -> None:
        self.platform = platform
        self._pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="wmm-job")

    def enqueue(self, job_id: str) -> None:
        from .tasks import execute_job

        def run() -> None:
            for _ in range(self.platform.settings.job_max_attempts):
                try:
                    execute_job(self.platform, job_id, raise_retryable=True)
                    return
                except Exception:  # noqa: BLE001, S112 - retryable failure, recorded in the jobs table
                    continue

        self._pool.submit(run)

    def ping(self) -> bool:
        return True

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=False)


class RQQueue:
    name = "redis"

    def __init__(
        self, redis_url: str, queue_name: str, job_timeout: int, max_attempts: int, connection: Any = None
    ) -> None:
        from redis import Redis
        from rq import Queue

        self.connection = connection or Redis.from_url(redis_url)
        self.queue = Queue(queue_name, connection=self.connection, default_timeout=job_timeout)
        self.max_attempts = max_attempts

    def enqueue(self, job_id: str) -> None:
        from rq import Retry

        retries = max(0, self.max_attempts - 1)
        self.queue.enqueue(
            "wisen_modelmigration.workers.tasks.run_job",
            job_id,
            job_id=job_id,
            retry=Retry(max=retries, interval=[10, 30, 60][:retries] or [10]) if retries else None,
            failure_ttl=7 * 24 * 3600,
            result_ttl=24 * 3600,
        )

    def ping(self) -> bool:
        try:
            return bool(self.connection.ping())
        except Exception:  # noqa: BLE001
            return False


def make_queue(settings: Settings, platform: Platform) -> JobQueue:
    if settings.redis_url:
        return RQQueue(settings.redis_url, settings.queue_name, settings.job_timeout_seconds, settings.job_max_attempts)
    log.info("WMM_REDIS_URL not set; using the in-process job queue")
    return ThreadQueue(platform, settings.worker_threads)


def run_worker() -> None:  # pragma: no cover - long-running process
    """Start an RQ worker for the configured queue (graceful shutdown on SIGTERM is handled by RQ)."""
    from redis import Redis
    from rq import Worker

    from ..exceptions import ConfigurationError
    from ..settings import Settings

    settings = Settings.from_env()
    if not settings.redis_url:
        raise ConfigurationError("WMM_REDIS_URL is required to run a worker")
    worker = Worker([settings.queue_name], connection=Redis.from_url(settings.redis_url))
    worker.work(with_scheduler=True)
