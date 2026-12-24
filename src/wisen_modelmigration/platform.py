"""Server-side services shared by the REST API and background workers.

Evaluations always run through the same :class:`MigrationRunner` as the SDK and CLI. Job
payloads carry only IDs and limits - never provider credentials, which workers read from their
own environment.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .evaluation.runner import MigrationRunner
from .exceptions import ConfigurationError, LiveModeNotAuthorizedError
from .migration.regression import compare_runs
from .providers.recorded import RecordingSet
from .settings import Settings
from .storage.database import Database
from .storage.repositories import (
    AccountsRepository,
    AuditRepository,
    DbCheckpoint,
    JobsRepository,
    MigrationStore,
    ProjectInfo,
)

log = logging.getLogger("wisen_modelmigration.platform")


def live_budget_ceiling(settings: Settings, project: ProjectInfo) -> Decimal | None:
    ceilings = [c for c in (settings.max_live_budget_usd, project.max_live_budget_usd) if c is not None]
    return min(ceilings) if ceilings else None


def check_live_allowed(settings: Settings, project: ProjectInfo, budget: Decimal | None) -> None:
    """Server-side gate for paid evaluations (checked when queued and again by the worker)."""
    if not settings.allow_live_evaluations:
        raise LiveModeNotAuthorizedError("live evaluations are disabled on this server (WMM_ALLOW_LIVE_EVALUATIONS)")
    if not project.live_evaluations_enabled:
        raise LiveModeNotAuthorizedError("live evaluations are not enabled for this project")
    if budget is None or budget <= 0:
        raise LiveModeNotAuthorizedError("live evaluations need a positive budget_usd")
    ceiling = live_budget_ceiling(settings, project)
    if ceiling is not None and budget > ceiling:
        raise LiveModeNotAuthorizedError(f"budget_usd exceeds the allowed ceiling of {ceiling}")


@dataclass
class Platform:
    settings: Settings
    db: Database
    store: MigrationStore
    accounts: AccountsRepository
    jobs: JobsRepository
    audit: AuditRepository
    queue: Any = None

    @classmethod
    def create(cls, settings: Settings, db: Database | None = None, queue: Any = None) -> Platform:
        db = db or Database(settings.database_url)
        platform = cls(
            settings=settings,
            db=db,
            store=MigrationStore(db),
            accounts=AccountsRepository(db, settings.secret_key),
            jobs=JobsRepository(db),
            audit=AuditRepository(db),
        )
        if queue is None:
            from .workers.queue import make_queue

            queue = make_queue(settings, platform)
        platform.queue = queue
        return platform

    def run_evaluation(self, project: ProjectInfo, run_id: str, *, job_id: str | None = None) -> str:
        info, config, dataset, params = self.store.run_context(project.id, run_id)
        if info.sealed:
            return run_id  # idempotent: a retried job never re-runs a completed evaluation
        mode = params.get("mode", info.mode)
        budget = Decimal(str(params["budget_usd"])) if params.get("budget_usd") is not None else None
        if mode == "live":
            check_live_allowed(self.settings, project, budget)
            if config.pricing_snapshot is None:
                raise ConfigurationError("the migration has no pricing snapshot; live evaluation cannot be bounded")
        recordings = RecordingSet.model_validate(params["recordings"]) if params.get("recordings") else None
        if mode == "offline" and recordings is None:
            raise ConfigurationError("offline evaluation needs recordings")
        self.store.mark_run_started(project.id, run_id)
        runner = MigrationRunner(
            config,
            dataset,
            recordings=recordings,
            checkpoint=DbCheckpoint(self.db, project.id, run_id),
            content_capture=project.content_capture,  # type: ignore[arg-type]
            run_id=run_id,
        )
        cancel = (lambda: self.jobs.is_cancel_requested(job_id)) if job_id else None
        report = asyncio.run(
            runner.arun(
                mode,
                budget_usd=budget,
                max_requests=params.get("max_requests"),
                repetitions=params.get("repetitions"),
                allow_live=mode == "live",
                cancel=cancel,
            )
        )
        self.store.save_report(project.id, run_id, report)
        log.info("evaluation completed", extra={"project_id": project.id, "run_id": run_id, "status": report.status})
        return run_id

    def run_comparison(
        self,
        project: ProjectInfo,
        baseline: str,
        candidate: str,
        *,
        side: str,
        allow_dataset_change: bool,
        actor: str | None,
    ) -> str:
        result = compare_runs(
            self.store.get_report(project.id, baseline),
            self.store.get_report(project.id, candidate),
            side=side,  # type: ignore[arg-type]
            allow_dataset_change=allow_dataset_change,
        )
        return self.store.save_comparison(project.id, baseline, candidate, side, result.model_dump(mode="json"), actor)

    def purge(self) -> int:
        removed = self.store.purge_expired(self.settings.retention_days)
        log.info("retention purge completed", extra={"runs_removed": removed})
        return removed
