"""SQLAlchemy schema (PostgreSQL for servers, SQLite for local use).

Tenant isolation: every row with evaluation data carries ``project_id`` and every repository
method takes the project ID. Completed (sealed) evaluation runs are immutable: the ORM refuses
updates to a sealed run and to stored results.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
    inspect,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from ..exceptions import ImmutableRecordError

SCHEMA_REVISION = "0001"


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware datetimes on every backend (SQLite stores naive values)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


PK = BigInteger().with_variant(Integer(), "sqlite")


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime}


def _fk(table: str, ondelete: str = "CASCADE") -> Any:
    return ForeignKey(f"{table}.id", ondelete=ondelete)


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("organization_id", "slug", name="uq_projects_org_slug"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(_fk("organizations"), index=True)
    slug: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_capture: Mapped[str] = mapped_column(String(20), default="metadata_only")
    live_evaluations_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    max_live_budget_usd: Mapped[Any] = mapped_column(Numeric(14, 6), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(_fk("organizations"), index=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    org_role: Mapped[str] = mapped_column(String(32), default="member")  # member | org_admin
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(nullable=True)


class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_members"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    user_id: Mapped[int] = mapped_column(_fk("users"), index=True)
    role: Mapped[str] = mapped_column(String(32))  # viewer | evaluator | project_admin
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class UserSession(Base):
    __tablename__ = "user_sessions"
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(_fk("users"), index=True)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime] = mapped_column()
    revoked_at: Mapped[datetime | None] = mapped_column(nullable=True)


class ProjectApiKey(Base):
    __tablename__ = "project_api_keys"
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    prefix: Mapped[str] = mapped_column(String(16), unique=True)
    key_hash: Mapped[str] = mapped_column(String(128))
    scopes: Mapped[list[Any]] = mapped_column(JSON, default=lambda: ["read"])
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by_user_id: Mapped[int | None] = mapped_column(_fk("users", "SET NULL"), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(nullable=True)


class PricingSnapshotRow(Base):
    __tablename__ = "pricing_snapshots"
    __table_args__ = (UniqueConstraint("project_id", "snapshot_id", "version", name="uq_pricing_project_id_version"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    snapshot_id: Mapped[str] = mapped_column(String(100))
    version: Mapped[str] = mapped_column(String(50))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ModelConfigRow(Base):
    __tablename__ = "model_configs"
    __table_args__ = (UniqueConstraint("project_id", "fingerprint", name="uq_model_configs_fp"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(200))
    fingerprint: Mapped[str] = mapped_column(String(80))
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class MigrationRow(Base):
    __tablename__ = "migrations"
    __table_args__ = (
        UniqueConstraint("project_id", "migration_id", name="uq_migrations_project_mid"),
        Index("ix_migrations_project_created", "project_id", "id"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"))
    migration_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_config_pk: Mapped[int] = mapped_column(_fk("model_configs", "RESTRICT"))
    target_config_pk: Mapped[int] = mapped_column(_fk("model_configs", "RESTRICT"))
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    config_fingerprint: Mapped[str] = mapped_column(String(80))
    created_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class DatasetRow(Base):
    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint("project_id", "dataset_id", name="uq_datasets_project_did"),
        UniqueConstraint("project_id", "fingerprint", name="uq_datasets_project_fp"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    dataset_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(50))
    fingerprint: Mapped[str] = mapped_column(String(80))
    case_count: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class TestCaseRow(Base):
    __tablename__ = "test_cases"
    __test__ = False
    __table_args__ = (
        UniqueConstraint("dataset_pk", "case_id", name="uq_test_cases_dataset_case"),
        Index("ix_test_cases_dataset_order", "dataset_pk", "position"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    dataset_pk: Mapped[int] = mapped_column(_fk("datasets"))
    case_id: Mapped[str] = mapped_column(String(128))
    position: Mapped[int] = mapped_column(Integer)
    priority: Mapped[str] = mapped_column(String(16))
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class EvaluationPolicyRow(Base):
    __tablename__ = "evaluation_policies"
    __table_args__ = (UniqueConstraint("project_id", "fingerprint", name="uq_policies_project_fp"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(50))
    fingerprint: Mapped[str] = mapped_column(String(80))
    policy: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class EvaluationRunRow(Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (
        UniqueConstraint("project_id", "run_id", name="uq_runs_project_run"),
        Index("ix_runs_project_migration", "project_id", "migration_pk", "id"),
        Index("ix_runs_project_status", "project_id", "status"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"))
    run_id: Mapped[str] = mapped_column(String(64))
    migration_pk: Mapped[int] = mapped_column(_fk("migrations"))
    dataset_pk: Mapped[int] = mapped_column(_fk("datasets", "RESTRICT"))
    mode: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(
        String(32), default="queued"
    )  # queued|running|completed|incomplete|cancelled|failed
    sealed: Mapped[bool] = mapped_column(Boolean, default=False)
    digest: Mapped[str | None] = mapped_column(String(80), nullable=True)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    report: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    source_pass_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    target_pass_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    paired_cases: Mapped[int | None] = mapped_column(Integer, nullable=True)
    job_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True)


class EvaluationResultRow(Base):
    __tablename__ = "evaluation_results"
    __table_args__ = (
        UniqueConstraint("run_pk", "case_id", "repetition", "side", name="uq_results_run_case_rep_side"),
        Index("ix_results_run_status", "run_pk", "side", "status"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    run_pk: Mapped[int] = mapped_column(_fk("evaluation_runs"))
    case_id: Mapped[str] = mapped_column(String(128))
    repetition: Mapped[int] = mapped_column(Integer)
    side: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    classification: Mapped[str] = mapped_column(String(24))
    failure_domain: Mapped[str | None] = mapped_column(String(24), nullable=True)
    outcome: Mapped[str] = mapped_column(String(24))
    critical: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[str] = mapped_column(String(16), default="medium")
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON)


class ProviderResponseRow(Base):
    """Request ledger and checkpoint. One row per (run, case, side, repetition)."""

    __tablename__ = "provider_responses"
    __table_args__ = (UniqueConstraint("run_pk", "request_key", name="uq_provider_responses_run_key"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    run_pk: Mapped[int] = mapped_column(_fk("evaluation_runs"))
    request_key: Mapped[str] = mapped_column(String(300))
    state: Mapped[str] = mapped_column(String(16))  # started | done
    attempts_started: Mapped[int] = mapped_column(Integer, default=1)
    response: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    recording: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    estimated_cost: Mapped[Any] = mapped_column(Numeric(14, 6), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True)


class ToolCallResultRow(Base):
    __tablename__ = "tool_call_results"
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    result_pk: Mapped[int] = mapped_column(_fk("evaluation_results"), index=True)
    tool_name: Mapped[str] = mapped_column(String(128))
    sequence_index: Mapped[int] = mapped_column(Integer)
    round_index: Mapped[int] = mapped_column(Integer, default=0)
    arguments_valid_json: Mapped[bool] = mapped_column(Boolean)
    schema_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    fixture_matched: Mapped[bool | None] = mapped_column(Boolean, nullable=True)


class ComparisonReportRow(Base):
    __tablename__ = "comparison_reports"
    __table_args__ = (UniqueConstraint("project_id", "comparison_id", name="uq_comparisons_project_cid"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    comparison_id: Mapped[str] = mapped_column(String(64))
    baseline_run_pk: Mapped[int] = mapped_column(_fk("evaluation_runs"))
    candidate_run_pk: Mapped[int] = mapped_column(_fk("evaluation_runs"))
    side: Mapped[str] = mapped_column(String(8))
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ReadinessAssessmentRow(Base):
    __tablename__ = "readiness_assessments"
    __table_args__ = (Index("ix_assessments_run", "project_id", "run_pk", "id"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"))
    assessment_id: Mapped[str] = mapped_column(String(64), unique=True)
    run_pk: Mapped[int] = mapped_column(_fk("evaluation_runs"))
    policy_pk: Mapped[int] = mapped_column(_fk("evaluation_policies", "RESTRICT"))
    status: Mapped[str] = mapped_column(String(32))
    assessment: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ApprovalRow(Base):
    __tablename__ = "approvals"
    __table_args__ = (UniqueConstraint("run_pk", "user_id", name="uq_approvals_run_user"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(_fk("projects"), index=True)
    run_pk: Mapped[int] = mapped_column(_fk("evaluation_runs"))
    user_id: Mapped[int] = mapped_column(_fk("users"))
    approved_by: Mapped[str] = mapped_column(String(200))
    report_digest: Mapped[str] = mapped_column(String(80))
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class JobRow(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("project_id", "idempotency_key", name="uq_jobs_project_idem"),
        Index("ix_jobs_status", "status", "created_at"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(64), unique=True)
    project_id: Mapped[int | None] = mapped_column(_fk("projects"), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), default="queued")
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result_ref: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(200), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_project_time", "project_id", "created_at"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    organization_id: Mapped[int | None] = mapped_column(_fk("organizations"), nullable=True)
    project_id: Mapped[int | None] = mapped_column(_fk("projects"), nullable=True)
    actor: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(String(300), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


@event.listens_for(EvaluationRunRow, "before_update")
def _sealed_runs_are_immutable(mapper: Any, connection: Any, target: EvaluationRunRow) -> None:
    history = inspect(target).attrs.sealed.history
    previous = (list(history.deleted) or list(history.unchanged) or [False])[0]
    if previous:
        raise ImmutableRecordError(f"evaluation run {target.run_id} is sealed and cannot be changed")


@event.listens_for(EvaluationResultRow, "before_update")
def _results_are_immutable(mapper: Any, connection: Any, target: EvaluationResultRow) -> None:
    raise ImmutableRecordError("stored evaluation results cannot be changed")
