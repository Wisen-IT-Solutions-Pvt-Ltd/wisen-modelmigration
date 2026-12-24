"""High-level local SDK.

``MigrationClient`` works without a server. Persistence is explicit: pass ``storage=`` (a
SQLAlchemy URL such as ``sqlite:///migration.db``) to keep migrations, datasets, sealed reports
and assessments; leave it ``None`` to keep everything in memory. No method makes a network call
unless you run a live evaluation with ``allow_live=True``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..compatibility.analyzer import CompatibilityReport, check_compatibility
from ..evaluation.checkpoint import JsonlCheckpoint
from ..evaluation.runner import MigrationRunner, Mode
from ..migration.assessment import assess_migration
from ..migration.regression import RunComparison, compare_runs
from ..models.configuration import MigrationConfig, ModelTarget
from ..models.datasets import MigrationDataset
from ..models.policies import MigrationPolicy, ReadinessAssessment
from ..models.results import EvaluationReport
from ..privacy import CaptureLevel
from ..providers.recorded import RecordingSet


class Migration:
    def __init__(self, client: MigrationClient, config: MigrationConfig, migration_id: str | None) -> None:
        self.client = client
        self.config = config
        self.migration_id = migration_id

    def check(self) -> CompatibilityReport:
        return check_compatibility(config=self.config)

    def runner(self, dataset: MigrationDataset, **kwargs: Any) -> MigrationRunner:
        kwargs.setdefault("content_capture", self.client.content_capture)
        return MigrationRunner(self.config, dataset, **kwargs)

    async def aevaluate(
        self,
        dataset: MigrationDataset,
        mode: Mode = "offline",
        *,
        recordings: RecordingSet | str | Path | None = None,
        checkpoint_path: str | Path | None = None,
        record_to: str | Path | None = None,
        **run_kwargs: Any,
    ) -> EvaluationReport:
        checkpoint = JsonlCheckpoint(checkpoint_path) if checkpoint_path else None
        run_id = self.client._create_run(self, dataset, mode, run_kwargs)
        runner = self.runner(dataset, recordings=recordings, checkpoint=checkpoint, run_id=run_id)
        report = await runner.arun(mode, **run_kwargs)
        if record_to is not None and mode == "live":
            runner.recordings_set().save(record_to)
        self.client._save_report(report)
        return report

    def evaluate(
        self,
        dataset: MigrationDataset,
        mode: Mode = "offline",
        *,
        recordings: RecordingSet | str | Path | None = None,
        checkpoint_path: str | Path | None = None,
        record_to: str | Path | None = None,
        **run_kwargs: Any,
    ) -> EvaluationReport:
        import asyncio

        return asyncio.run(
            self.aevaluate(
                dataset, mode, recordings=recordings, checkpoint_path=checkpoint_path, record_to=record_to, **run_kwargs
            )
        )

    def assess(
        self, report: EvaluationReport, policy: MigrationPolicy | dict[str, Any] | None = None
    ) -> ReadinessAssessment:
        policy = policy if policy is not None else self.config.evaluation_policy
        assessment = assess_migration(report, policy)
        self.client._save_assessment(report, policy, assessment)
        return assessment


class MigrationClient:
    def __init__(
        self,
        project: str = "default",
        storage: str | None = None,
        *,
        content_capture: CaptureLevel = "redacted",
        auto_migrate_schema: bool = True,
    ) -> None:
        self.project = project
        self.content_capture = content_capture
        self._db: Any = None
        self._store: Any = None
        self._project_id: int | None = None
        self._runs: dict[str, str] = {}
        if storage is not None:
            from ..storage.database import Database
            from ..storage.repositories import AccountsRepository, MigrationStore

            self._db = Database(storage)
            if auto_migrate_schema:
                self._db.upgrade()
            accounts = AccountsRepository(self._db, secret_key="local-sdk-no-credentials")  # noqa: S106 - no keys are issued locally
            org_id = accounts.get_organization_id("local") or accounts.create_organization("local", "Local")
            found = accounts.find_project(org_id, project)
            self._project_id = (found or accounts.create_project(org_id, project, project)).id
            self._store = MigrationStore(self._db)

    # context manager / cleanup
    def close(self) -> None:
        if self._db is not None:
            self._db.dispose()
            self._db = None

    def __enter__(self) -> MigrationClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def persistent(self) -> bool:
        return self._store is not None

    def create_migration(
        self, name: str, source: ModelTarget | dict[str, Any], target: ModelTarget | dict[str, Any], **fields: Any
    ) -> Migration:
        config = MigrationConfig(name=name, source=source, target=target, **fields)
        return self.add_migration(config)

    def add_migration(self, config: MigrationConfig) -> Migration:
        migration_id = None
        if self._store is not None:
            assert self._project_id is not None
            migration_id = self._store.create_migration(self._project_id, config).migration_id
        return Migration(self, config, migration_id)

    def get_migration(self, migration_id: str) -> Migration:
        self._require_storage()
        _, config = self._store.get_migration(self._project_id, migration_id)
        return Migration(self, config, migration_id)

    def list_migrations(self) -> list[Any]:
        self._require_storage()
        return list(self._store.list_migrations(self._project_id, limit=200).items)

    def list_runs(self, migration_id: str | None = None) -> list[Any]:
        self._require_storage()
        return list(self._store.list_runs(self._project_id, migration_id=migration_id, limit=200).items)

    def get_report(self, run_id: str) -> EvaluationReport:
        self._require_storage()
        report: EvaluationReport = self._store.get_report(self._project_id, run_id)
        return report

    def compare(
        self, baseline: EvaluationReport | str, candidate: EvaluationReport | str, **kwargs: Any
    ) -> RunComparison:
        b = self.get_report(baseline) if isinstance(baseline, str) else baseline
        c = self.get_report(candidate) if isinstance(candidate, str) else candidate
        return compare_runs(b, c, **kwargs)

    # internals
    def _require_storage(self) -> None:
        if self._store is None:
            raise RuntimeError("this client has no storage; create it with storage='sqlite:///migration.db'")

    def _create_run(
        self, migration: Migration, dataset: MigrationDataset, mode: str, params: dict[str, Any]
    ) -> str | None:
        if self._store is None or migration.migration_id is None:
            return None
        ds = self._store.save_dataset(self._project_id, dataset)
        safe_params = {k: str(v) for k, v in params.items() if k in ("budget_usd", "max_requests", "repetitions")}
        run = self._store.create_run(
            self._project_id, migration.migration_id, ds.dataset_id, mode=mode, params=safe_params, created_by="sdk"
        )
        self._store.mark_run_started(self._project_id, run.run_id)
        return str(run.run_id)

    def _save_report(self, report: EvaluationReport) -> None:
        if self._store is not None:
            try:
                self._store.get_run(self._project_id, report.run_id)
            except Exception:  # noqa: BLE001 - run was created without storage
                return
            self._store.save_report(self._project_id, report.run_id, report)

    def _save_assessment(self, report: EvaluationReport, policy: Any, assessment: ReadinessAssessment) -> None:
        if self._store is None:
            return
        try:
            self._store.get_run(self._project_id, report.run_id)
        except Exception:  # noqa: BLE001 - report not stored
            return
        policy_obj = policy if isinstance(policy, MigrationPolicy) else MigrationPolicy.model_validate(policy or {})
        self._store.save_assessment(self._project_id, report.run_id, policy_obj, assessment, created_by="sdk")


@contextmanager
def migration_client(**kwargs: Any) -> Iterator[MigrationClient]:
    client = MigrationClient(**kwargs)
    try:
        yield client
    finally:
        client.close()
