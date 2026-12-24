"""Repositories. Every evaluation-data method takes a project ID and filters on it."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, delete, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..exceptions import ConflictError, ImmutableRecordError, NotFoundError, ValidationError
from ..metrics.pricing import PricingSnapshot
from ..models.configuration import MigrationConfig
from ..models.datasets import MigrationDataset, TestCase
from ..models.policies import Approval, MigrationPolicy, ReadinessAssessment
from ..models.responses import NormalizedResponse
from ..models.results import EvaluationReport
from ..security import generate_api_key, generate_session_token, hash_password, keyed_hash, verify_password
from .database import Database
from .orm import (
    ApprovalRow,
    AuditLog,
    ComparisonReportRow,
    DatasetRow,
    EvaluationPolicyRow,
    EvaluationResultRow,
    EvaluationRunRow,
    JobRow,
    MigrationRow,
    ModelConfigRow,
    Organization,
    PricingSnapshotRow,
    Project,
    ProjectApiKey,
    ProjectMember,
    ProviderResponseRow,
    ReadinessAssessmentRow,
    TestCaseRow,
    ToolCallResultRow,
    User,
    UserSession,
    utcnow,
)

ROLES = ("viewer", "evaluator", "project_admin")
ROLE_RANK = {"viewer": 1, "evaluator": 2, "project_admin": 3}
SCOPES = ("read", "evaluate", "manage")
MAX_PAGE = 200


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def _insert_ignore(session: Session, table: Any, rows: list[dict[str, Any]], conflict: list[str]) -> int:
    """INSERT ... ON CONFLICT DO NOTHING; returns how many rows were inserted.

    Counted with RETURNING, because DBAPI rowcount is not reliable for this statement on every driver.
    """
    if not rows:
        return 0
    dialect = session.get_bind().dialect.name
    stmt: Any
    if dialect == "postgresql":
        stmt = pg_insert(table).values(rows).on_conflict_do_nothing(index_elements=conflict)
    else:
        stmt = sqlite_insert(table).values(rows).on_conflict_do_nothing(index_elements=conflict)
    return len(session.execute(stmt.returning(table.c.id)).all())


class Page(BaseModel):
    model_config = ConfigDict(frozen=True)
    items: list[Any]
    next_cursor: str | None = None
    total: int | None = None


def _limit(limit: int) -> int:
    return max(1, min(int(limit), MAX_PAGE))


# ---------------------------------------------------------------------------------- DTOs


class ProjectInfo(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)
    id: int
    organization_id: int
    slug: str
    name: str
    retention_days: int | None = None
    content_capture: str = "metadata_only"
    live_evaluations_enabled: bool = False
    max_live_budget_usd: Decimal | None = None


class UserInfo(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)
    id: int
    organization_id: int
    email: str
    display_name: str | None = None
    org_role: str
    is_active: bool


class ApiKeyInfo(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)
    id: int
    project_id: int
    name: str
    prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class JobInfo(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)
    job_id: str
    project_id: int | None
    kind: str
    status: str
    params: dict[str, Any]
    result_ref: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    attempts: int
    max_attempts: int
    cancel_requested: bool
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: float | None = None


class MigrationInfo(BaseModel):
    model_config = ConfigDict(frozen=True)
    migration_id: str
    name: str
    description: str | None
    source: str
    target: str
    config_fingerprint: str
    created_at: datetime
    latest_run: dict[str, Any] | None = None


class DatasetInfo(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)
    dataset_id: str
    name: str
    version: str
    fingerprint: str
    case_count: int
    description: str | None = None
    created_at: datetime


class RunInfo(BaseModel):
    model_config = ConfigDict(frozen=True)
    run_id: str
    migration_id: str
    dataset_id: str
    mode: str
    status: str
    sealed: bool
    digest: str | None
    source_pass_rate: float | None
    target_pass_rate: float | None
    paired_cases: int | None
    job_id: str | None
    error_code: str | None
    created_by: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    latest_readiness: str | None = None


# ------------------------------------------------------------------------------ accounts


class AccountsRepository:
    def __init__(self, db: Database, secret_key: str) -> None:
        self.db = db
        self.secret_key = secret_key

    def create_organization(self, slug: str, name: str) -> int:
        with self.db.session() as s:
            org = Organization(slug=slug, name=name)
            s.add(org)
            s.flush()
            return org.id

    def get_organization_id(self, slug: str) -> int | None:
        with self.db.session() as s:
            return s.execute(select(Organization.id).where(Organization.slug == slug)).scalar_one_or_none()

    def create_project(
        self, organization_id: int, slug: str, name: str, retention_days: int | None = None
    ) -> ProjectInfo:
        with self.db.session() as s:
            exists = s.execute(
                select(Project.id).where(Project.organization_id == organization_id, Project.slug == slug)
            ).scalar_one_or_none()
            if exists is not None:
                raise ConflictError("a project with this slug already exists")
            p = Project(organization_id=organization_id, slug=slug, name=name, retention_days=retention_days)
            s.add(p)
            s.flush()
            return ProjectInfo.model_validate(p)

    def get_project(self, project_id: int) -> ProjectInfo | None:
        with self.db.session() as s:
            p = s.get(Project, project_id)
            return ProjectInfo.model_validate(p) if p else None

    def find_project(self, organization_id: int, slug: str) -> ProjectInfo | None:
        with self.db.session() as s:
            p = s.execute(
                select(Project).where(Project.organization_id == organization_id, Project.slug == slug)
            ).scalar_one_or_none()
            return ProjectInfo.model_validate(p) if p else None

    def update_project(self, project_id: int, **values: Any) -> ProjectInfo:
        allowed = ("name", "retention_days", "content_capture", "live_evaluations_enabled", "max_live_budget_usd")
        with self.db.session() as s:
            p = s.get(Project, project_id)
            if p is None:
                raise NotFoundError("project not found")
            for key, value in values.items():
                if key in allowed and value is not None:
                    setattr(p, key, value)
            s.flush()
            return ProjectInfo.model_validate(p)

    def projects_for_user(self, user: UserInfo) -> list[tuple[ProjectInfo, str]]:
        with self.db.session() as s:
            if user.org_role == "org_admin":
                rows = s.execute(
                    select(Project).where(Project.organization_id == user.organization_id).order_by(Project.slug)
                ).scalars()
                return [(ProjectInfo.model_validate(p), "project_admin") for p in rows]
            joined = s.execute(
                select(Project, ProjectMember.role)
                .join(ProjectMember, ProjectMember.project_id == Project.id)
                .where(ProjectMember.user_id == user.id, Project.organization_id == user.organization_id)
                .order_by(Project.slug)
            ).all()
            return [(ProjectInfo.model_validate(p), role) for p, role in joined]

    def create_user(
        self,
        organization_id: int,
        email: str,
        password: str,
        *,
        org_role: str = "member",
        display_name: str | None = None,
    ) -> UserInfo:
        if org_role not in ("member", "org_admin"):
            raise ValueError("org_role must be member or org_admin")
        with self.db.session() as s:
            u = User(
                organization_id=organization_id,
                email=email.strip().lower(),
                password_hash=hash_password(password),
                org_role=org_role,
                display_name=display_name,
                is_active=True,
            )
            s.add(u)
            try:
                s.flush()
            except IntegrityError:
                raise ConflictError("a user with this email already exists") from None
            return UserInfo.model_validate(u)

    def get_user(self, user_id: int) -> UserInfo | None:
        with self.db.session() as s:
            u = s.get(User, user_id)
            return UserInfo.model_validate(u) if u else None

    def authenticate(self, email: str, password: str) -> UserInfo | None:
        with self.db.session() as s:
            u = s.execute(select(User).where(User.email == email.strip().lower())).scalar_one_or_none()
            if u is None:
                verify_password(password, hash_password("timing-equalizer-password"))
                return None
            if not u.is_active or not verify_password(password, u.password_hash):
                return None
            u.last_login_at = utcnow()
            return UserInfo.model_validate(u)

    def set_membership(self, project_id: int, user_id: int, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        with self.db.session() as s:
            project = s.get(Project, project_id)
            user = s.get(User, user_id)
            if project is None or user is None or project.organization_id != user.organization_id:
                raise NotFoundError("project or user not found in this organization")
            m = s.execute(
                select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user_id)
            ).scalar_one_or_none()
            if m is None:
                s.add(ProjectMember(project_id=project_id, user_id=user_id, role=role))
            else:
                m.role = role

    def project_role(self, user: UserInfo, project_id: int) -> str | None:
        with self.db.session() as s:
            p = s.get(Project, project_id)
            if p is None or p.organization_id != user.organization_id:
                return None
            if user.org_role == "org_admin":
                return "project_admin"
            return s.execute(
                select(ProjectMember.role).where(
                    ProjectMember.project_id == project_id, ProjectMember.user_id == user.id
                )
            ).scalar_one_or_none()

    def create_session(self, user_id: int, ttl: timedelta) -> str:
        token = generate_session_token()
        with self.db.session() as s:
            s.add(
                UserSession(user_id=user_id, token_hash=keyed_hash(token, self.secret_key), expires_at=utcnow() + ttl)
            )
        return token

    def resolve_session(self, token: str) -> UserInfo | None:
        with self.db.session() as s:
            row = s.execute(
                select(UserSession, User)
                .join(User, User.id == UserSession.user_id)
                .where(UserSession.token_hash == keyed_hash(token, self.secret_key))
            ).first()
            if row is None:
                return None
            sess, user = row
            if sess.revoked_at is not None or sess.expires_at <= utcnow() or not user.is_active:
                return None
            return UserInfo.model_validate(user)

    def revoke_session(self, token: str) -> None:
        with self.db.session() as s:
            s.execute(
                update(UserSession)
                .where(UserSession.token_hash == keyed_hash(token, self.secret_key))
                .values(revoked_at=utcnow())
            )

    def create_api_key(
        self,
        project_id: int,
        name: str,
        scopes: Sequence[str] = ("read",),
        created_by: int | None = None,
        expires_at: datetime | None = None,
    ) -> tuple[str, ApiKeyInfo]:
        bad = set(scopes) - set(SCOPES)
        if bad:
            raise ValueError(f"unknown scopes: {sorted(bad)}")
        key, prefix = generate_api_key()
        with self.db.session() as s:
            row = ProjectApiKey(
                project_id=project_id,
                name=name,
                prefix=prefix,
                key_hash=keyed_hash(key, self.secret_key),
                scopes=list(scopes),
                created_by_user_id=created_by,
                expires_at=expires_at,
            )
            s.add(row)
            s.flush()
            return key, ApiKeyInfo.model_validate(row)

    def resolve_api_key(self, key: str, prefix: str) -> ApiKeyInfo | None:
        from ..security import constant_time_equals

        with self.db.session() as s:
            row = s.execute(select(ProjectApiKey).where(ProjectApiKey.prefix == prefix)).scalar_one_or_none()
            if row is None or not constant_time_equals(row.key_hash, keyed_hash(key, self.secret_key)):
                return None
            now = utcnow()
            if row.revoked_at is not None or (row.expires_at is not None and row.expires_at <= now):
                return None
            if row.last_used_at is None or now - row.last_used_at > timedelta(minutes=1):
                row.last_used_at = now
            return ApiKeyInfo.model_validate(row)

    def list_api_keys(self, project_id: int) -> list[ApiKeyInfo]:
        with self.db.session() as s:
            rows = s.execute(
                select(ProjectApiKey).where(ProjectApiKey.project_id == project_id).order_by(ProjectApiKey.id)
            )
            return [ApiKeyInfo.model_validate(r) for r in rows.scalars()]

    def revoke_api_key(self, project_id: int, key_id: int) -> ApiKeyInfo:
        with self.db.session() as s:
            row = s.execute(
                select(ProjectApiKey).where(ProjectApiKey.id == key_id, ProjectApiKey.project_id == project_id)
            ).scalar_one_or_none()
            if row is None:
                raise NotFoundError("api key not found")
            row.revoked_at = row.revoked_at or utcnow()
            s.flush()
            return ApiKeyInfo.model_validate(row)

    def rotate_api_key(
        self, project_id: int, key_id: int, grace: timedelta = timedelta(hours=24), created_by: int | None = None
    ) -> tuple[str, ApiKeyInfo]:
        """Create a replacement key; the old key keeps working until the grace period ends."""
        with self.db.session() as s:
            old = s.execute(
                select(ProjectApiKey).where(ProjectApiKey.id == key_id, ProjectApiKey.project_id == project_id)
            ).scalar_one_or_none()
            if old is None or old.revoked_at is not None:
                raise NotFoundError("api key not found")
            deadline = utcnow() + grace
            if old.expires_at is None or old.expires_at > deadline:
                old.expires_at = deadline
            name, scopes = old.name, list(old.scopes)
        return self.create_api_key(project_id, name, scopes, created_by)


# ------------------------------------------------------------------------- migrations


def _migration_info(
    row: MigrationRow, latest: EvaluationRunRow | None = None, readiness: str | None = None
) -> MigrationInfo:
    cfg = row.config
    return MigrationInfo(
        migration_id=row.migration_id,
        name=row.name,
        description=row.description,
        source=f"{cfg['source']['provider']}:{cfg['source']['model']}",
        target=f"{cfg['target']['provider']}:{cfg['target']['model']}",
        config_fingerprint=row.config_fingerprint,
        created_at=row.created_at,
        latest_run={
            "run_id": latest.run_id,
            "status": latest.status,
            "mode": latest.mode,
            "target_pass_rate": latest.target_pass_rate,
            "source_pass_rate": latest.source_pass_rate,
            "completed_at": latest.completed_at,
            "readiness": readiness,
        }
        if latest
        else None,
    )


class MigrationStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # model configs and migrations
    def _model_config(self, s: Session, project_id: int, data: dict[str, Any]) -> int:
        from .._util import fingerprint

        fp = fingerprint(data)
        _insert_ignore(
            s,
            ModelConfigRow.__table__,
            [
                {
                    "project_id": project_id,
                    "provider": data["provider"],
                    "model": data["model"],
                    "fingerprint": fp,
                    "config": data,
                    "created_at": utcnow(),
                }
            ],
            ["project_id", "fingerprint"],
        )
        return int(
            s.execute(
                select(ModelConfigRow.id).where(
                    ModelConfigRow.project_id == project_id, ModelConfigRow.fingerprint == fp
                )
            ).scalar_one()
        )

    def create_migration(
        self, project_id: int, config: MigrationConfig, created_by: str | None = None
    ) -> MigrationInfo:
        data = config.model_dump(mode="json")
        with self.db.session() as s:
            row = MigrationRow(
                project_id=project_id,
                migration_id=_new_id("mig"),
                name=config.name,
                description=config.description,
                source_config_pk=self._model_config(s, project_id, data["source"]),
                target_config_pk=self._model_config(s, project_id, data["target"]),
                config=data,
                config_fingerprint=config.fingerprint(),
                created_by=created_by,
            )
            s.add(row)
            s.flush()
            return _migration_info(row)

    def _migration_row(self, s: Session, project_id: int, migration_id: str) -> MigrationRow:
        row = s.execute(
            select(MigrationRow).where(MigrationRow.project_id == project_id, MigrationRow.migration_id == migration_id)
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("migration not found")
        return row

    def get_migration(self, project_id: int, migration_id: str) -> tuple[MigrationInfo, MigrationConfig]:
        with self.db.session() as s:
            row = self._migration_row(s, project_id, migration_id)
            latest = s.execute(
                select(EvaluationRunRow)
                .where(EvaluationRunRow.project_id == project_id, EvaluationRunRow.migration_pk == row.id)
                .order_by(EvaluationRunRow.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            readiness = self._latest_readiness(s, project_id, latest.id) if latest else None
            return _migration_info(row, latest, readiness), MigrationConfig.model_validate(row.config)

    def _latest_readiness(self, s: Session, project_id: int, run_pk: int) -> str | None:
        return s.execute(
            select(ReadinessAssessmentRow.status)
            .where(ReadinessAssessmentRow.project_id == project_id, ReadinessAssessmentRow.run_pk == run_pk)
            .order_by(ReadinessAssessmentRow.id.desc())
            .limit(1)
        ).scalar_one_or_none()

    def list_migrations(
        self, project_id: int, *, limit: int = 50, cursor: str | None = None, search: str | None = None
    ) -> Page:
        with self.db.session() as s:
            q = select(MigrationRow).where(MigrationRow.project_id == project_id)
            if search:
                escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                q = q.where(MigrationRow.name.ilike(f"%{escaped}%", escape="\\"))
            if cursor:
                q = q.where(MigrationRow.id < int(cursor))
            rows = list(s.execute(q.order_by(MigrationRow.id.desc()).limit(_limit(limit) + 1)).scalars())
            more = len(rows) > _limit(limit)
            rows = rows[: _limit(limit)]
            items = []
            for row in rows:
                latest = s.execute(
                    select(EvaluationRunRow)
                    .where(EvaluationRunRow.project_id == project_id, EvaluationRunRow.migration_pk == row.id)
                    .order_by(EvaluationRunRow.id.desc())
                    .limit(1)
                ).scalar_one_or_none()
                readiness = self._latest_readiness(s, project_id, latest.id) if latest else None
                items.append(_migration_info(row, latest, readiness))
            return Page(items=items, next_cursor=str(rows[-1].id) if more and rows else None)

    # datasets
    def save_dataset(self, project_id: int, dataset: MigrationDataset) -> DatasetInfo:
        fp = dataset.fingerprint()
        with self.db.session() as s:
            existing = s.execute(
                select(DatasetRow).where(DatasetRow.project_id == project_id, DatasetRow.fingerprint == fp)
            ).scalar_one_or_none()
            if existing is not None:
                return DatasetInfo.model_validate(existing)
            row = DatasetRow(
                project_id=project_id,
                dataset_id=_new_id("ds"),
                name=dataset.name,
                version=dataset.version,
                fingerprint=fp,
                case_count=len(dataset.cases),
                description=dataset.description,
            )
            s.add(row)
            s.flush()
            s.execute(
                insert(TestCaseRow),
                [
                    {
                        "project_id": project_id,
                        "dataset_pk": row.id,
                        "case_id": c.id,
                        "position": i,
                        "priority": c.priority,
                        "tags": c.tags,
                        "data": c.model_dump(mode="json"),
                    }
                    for i, c in enumerate(dataset.cases)
                ],
            )
            return DatasetInfo.model_validate(row)

    def _dataset_row(self, s: Session, project_id: int, dataset_id: str) -> DatasetRow:
        row = s.execute(
            select(DatasetRow).where(DatasetRow.project_id == project_id, DatasetRow.dataset_id == dataset_id)
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("dataset not found")
        return row

    def get_dataset(self, project_id: int, dataset_id: str) -> tuple[DatasetInfo, MigrationDataset]:
        with self.db.session() as s:
            row = self._dataset_row(s, project_id, dataset_id)
            cases = s.execute(
                select(TestCaseRow.data).where(TestCaseRow.dataset_pk == row.id).order_by(TestCaseRow.position)
            ).scalars()
            dataset = MigrationDataset(
                name=row.name,
                version=row.version,
                description=row.description,
                cases=[TestCase.model_validate(c) for c in cases],
            )
            return DatasetInfo.model_validate(row), dataset

    def list_datasets(self, project_id: int, *, limit: int = 50, cursor: str | None = None) -> Page:
        with self.db.session() as s:
            q = select(DatasetRow).where(DatasetRow.project_id == project_id)
            if cursor:
                q = q.where(DatasetRow.id < int(cursor))
            rows = list(s.execute(q.order_by(DatasetRow.id.desc()).limit(_limit(limit) + 1)).scalars())
            more = len(rows) > _limit(limit)
            rows = rows[: _limit(limit)]
            return Page(
                items=[DatasetInfo.model_validate(r) for r in rows],
                next_cursor=str(rows[-1].id) if more and rows else None,
            )

    def list_cases(
        self,
        project_id: int,
        dataset_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
        tag: str | None = None,
        priority: str | None = None,
    ) -> Page:
        with self.db.session() as s:
            row = self._dataset_row(s, project_id, dataset_id)
            q = select(TestCaseRow).where(TestCaseRow.project_id == project_id, TestCaseRow.dataset_pk == row.id)
            if priority:
                q = q.where(TestCaseRow.priority == priority)
            if cursor:
                q = q.where(TestCaseRow.position > int(cursor))
            q = q.order_by(TestCaseRow.position)
            if tag:
                # tags are JSON; filter in Python over a bounded window
                candidates = [r for r in s.execute(q.limit(5000)).scalars() if tag in (r.tags or [])]
            else:
                candidates = list(s.execute(q.limit(_limit(limit) + 1)).scalars())
            more = len(candidates) > _limit(limit)
            page = candidates[: _limit(limit)]
            return Page(
                items=[r.data for r in page],
                next_cursor=str(page[-1].position) if more and page else None,
                total=row.case_count,
            )

    # policies and pricing
    def save_policy(self, project_id: int, policy: MigrationPolicy) -> int:
        fp = policy.fingerprint()
        with self.db.session() as s:
            _insert_ignore(
                s,
                EvaluationPolicyRow.__table__,
                [
                    {
                        "project_id": project_id,
                        "name": policy.name,
                        "version": policy.version,
                        "fingerprint": fp,
                        "policy": policy.model_dump(mode="json"),
                        "created_at": utcnow(),
                    }
                ],
                ["project_id", "fingerprint"],
            )
            return int(
                s.execute(
                    select(EvaluationPolicyRow.id).where(
                        EvaluationPolicyRow.project_id == project_id, EvaluationPolicyRow.fingerprint == fp
                    )
                ).scalar_one()
            )

    def save_pricing(self, project_id: int, snapshot: PricingSnapshot) -> None:
        with self.db.session() as s:
            created = _insert_ignore(
                s,
                PricingSnapshotRow.__table__,
                [
                    {
                        "project_id": project_id,
                        "snapshot_id": snapshot.id,
                        "version": snapshot.version,
                        "snapshot": snapshot.model_dump(mode="json"),
                        "created_at": utcnow(),
                    }
                ],
                ["project_id", "snapshot_id", "version"],
            )
            if not created:
                stored = s.execute(
                    select(PricingSnapshotRow.snapshot).where(
                        PricingSnapshotRow.project_id == project_id,
                        PricingSnapshotRow.snapshot_id == snapshot.id,
                        PricingSnapshotRow.version == snapshot.version,
                    )
                ).scalar_one()
                if stored != snapshot.model_dump(mode="json"):
                    raise ConflictError(
                        "a different pricing snapshot with this id and version exists; bump the version"
                    )

    def get_pricing(self, project_id: int, snapshot_id: str, version: str | None = None) -> PricingSnapshot:
        with self.db.session() as s:
            q = select(PricingSnapshotRow).where(
                PricingSnapshotRow.project_id == project_id, PricingSnapshotRow.snapshot_id == snapshot_id
            )
            if version:
                q = q.where(PricingSnapshotRow.version == version)
            row = s.execute(q.order_by(PricingSnapshotRow.id.desc()).limit(1)).scalar_one_or_none()
            if row is None:
                raise NotFoundError("pricing snapshot not found")
            return PricingSnapshot.model_validate(row.snapshot)

    def list_pricing(self, project_id: int) -> list[dict[str, Any]]:
        with self.db.session() as s:
            rows = s.execute(
                select(PricingSnapshotRow)
                .where(PricingSnapshotRow.project_id == project_id)
                .order_by(PricingSnapshotRow.id.desc())
                .limit(200)
            ).scalars()
            return [
                {"id": r.snapshot_id, "version": r.version, "created_at": r.created_at, "snapshot": r.snapshot}
                for r in rows
            ]

    # runs
    def create_run(
        self,
        project_id: int,
        migration_id: str,
        dataset_id: str,
        *,
        mode: str,
        params: dict[str, Any],
        created_by: str | None,
    ) -> RunInfo:
        with self.db.session() as s:
            mig = self._migration_row(s, project_id, migration_id)
            ds = self._dataset_row(s, project_id, dataset_id)
            row = EvaluationRunRow(
                project_id=project_id,
                run_id=_new_id("run"),
                migration_pk=mig.id,
                dataset_pk=ds.id,
                mode=mode,
                status="queued",
                params=params,
                created_by=created_by,
            )
            s.add(row)
            s.flush()
            return self._run_info(s, row)

    def _run_info(self, s: Session, row: EvaluationRunRow) -> RunInfo:
        mig_id = s.execute(select(MigrationRow.migration_id).where(MigrationRow.id == row.migration_pk)).scalar_one()
        ds_id = s.execute(select(DatasetRow.dataset_id).where(DatasetRow.id == row.dataset_pk)).scalar_one()
        return RunInfo(
            run_id=row.run_id,
            migration_id=mig_id,
            dataset_id=ds_id,
            mode=row.mode,
            status=row.status,
            sealed=row.sealed,
            digest=row.digest,
            source_pass_rate=row.source_pass_rate,
            target_pass_rate=row.target_pass_rate,
            paired_cases=row.paired_cases,
            job_id=row.job_id,
            error_code=row.error_code,
            created_by=row.created_by,
            created_at=row.created_at,
            started_at=row.started_at,
            completed_at=row.completed_at,
            latest_readiness=self._latest_readiness(s, row.project_id, row.id),
        )

    def _run_row(self, s: Session, project_id: int, run_id: str) -> EvaluationRunRow:
        row = s.execute(
            select(EvaluationRunRow).where(EvaluationRunRow.project_id == project_id, EvaluationRunRow.run_id == run_id)
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("evaluation run not found")
        return row

    def run_context(
        self, project_id: int, run_id: str
    ) -> tuple[RunInfo, MigrationConfig, MigrationDataset, dict[str, Any]]:
        info = self.get_run(project_id, run_id)
        _, config = self.get_migration(project_id, info.migration_id)
        _, dataset = self.get_dataset(project_id, info.dataset_id)
        with self.db.session() as s:
            params = dict(self._run_row(s, project_id, run_id).params)
        return info, config, dataset, params

    def set_run_job(self, project_id: int, run_id: str, job_id: str) -> None:
        with self.db.session() as s:
            row = self._run_row(s, project_id, run_id)
            if not row.sealed:
                row.job_id = job_id

    def mark_run_started(self, project_id: int, run_id: str) -> None:
        with self.db.session() as s:
            row = self._run_row(s, project_id, run_id)
            if row.sealed:
                raise ImmutableRecordError("run already completed")
            row.status, row.started_at = "running", row.started_at or utcnow()

    def mark_run_failed(self, project_id: int, run_id: str, code: str) -> None:
        with self.db.session() as s:
            row = self._run_row(s, project_id, run_id)
            if not row.sealed:
                row.status, row.error_code, row.completed_at = "failed", code[:64], utcnow()

    def mark_run_cancelled(self, project_id: int, run_id: str) -> None:
        with self.db.session() as s:
            row = self._run_row(s, project_id, run_id)
            if not row.sealed:
                row.status, row.completed_at = "cancelled", utcnow()

    def save_report(self, project_id: int, run_id: str, report: EvaluationReport) -> RunInfo:
        """Store a finished report and seal the run (exactly once)."""
        if report.digest is None:
            raise ValidationError("report must be sealed (digest missing)")
        with self.db.session() as s:
            row = self._run_row(s, project_id, run_id)
            if row.sealed:
                if row.digest == report.digest:
                    return self._run_info(s, row)
                raise ImmutableRecordError("run already holds a different sealed report")
            row.report = report.model_dump(mode="json")
            row.status = report.status
            row.digest = report.digest
            row.sealed = True
            row.completed_at = utcnow()
            row.source_pass_rate = report.source_summary.pass_rate
            row.target_pass_rate = report.target_summary.pass_rate
            row.paired_cases = report.comparison.paired_cases
            s.flush()
            for pair in report.results:
                for side in (pair.source, pair.target):
                    usage = side.response.usage
                    result = EvaluationResultRow(
                        project_id=project_id,
                        run_pk=row.id,
                        case_id=pair.case_id,
                        repetition=pair.repetition,
                        side=side.side,
                        status=side.status.value,
                        classification=pair.classification,
                        failure_domain=side.failure_domain,
                        outcome=side.response.outcome,
                        critical=side.critical,
                        priority=pair.priority,
                        tags=pair.tags,
                        latency_ms=side.response.latency_ms,
                        input_tokens=usage.input_tokens if usage else None,
                        output_tokens=usage.output_tokens if usage else None,
                        detail=side.model_dump(mode="json"),
                    )
                    s.add(result)
                    s.flush()
                    for call in side.response.tool_calls:
                        s.add(
                            ToolCallResultRow(
                                project_id=project_id,
                                result_pk=result.id,
                                tool_name=call.tool_name[:128],
                                sequence_index=call.sequence_index,
                                round_index=call.round_index,
                                arguments_valid_json=call.arguments_valid_json,
                                schema_valid=call.schema_valid,
                                fixture_matched=call.fixture_matched,
                            )
                        )
            return self._run_info(s, row)

    def get_run(self, project_id: int, run_id: str) -> RunInfo:
        with self.db.session() as s:
            return self._run_info(s, self._run_row(s, project_id, run_id))

    def get_report(self, project_id: int, run_id: str) -> EvaluationReport:
        with self.db.session() as s:
            row = self._run_row(s, project_id, run_id)
            if row.report is None:
                raise NotFoundError("the run has no report yet")
            return EvaluationReport.model_validate(row.report)

    def list_runs(
        self,
        project_id: int,
        *,
        migration_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page:
        with self.db.session() as s:
            q = select(EvaluationRunRow).where(EvaluationRunRow.project_id == project_id)
            if migration_id:
                q = q.where(EvaluationRunRow.migration_pk == self._migration_row(s, project_id, migration_id).id)
            if status:
                q = q.where(EvaluationRunRow.status == status)
            if cursor:
                q = q.where(EvaluationRunRow.id < int(cursor))
            rows = list(s.execute(q.order_by(EvaluationRunRow.id.desc()).limit(_limit(limit) + 1)).scalars())
            more = len(rows) > _limit(limit)
            rows = rows[: _limit(limit)]
            return Page(
                items=[self._run_info(s, r) for r in rows], next_cursor=str(rows[-1].id) if more and rows else None
            )

    def list_results(
        self,
        project_id: int,
        run_id: str,
        *,
        side: str | None = None,
        status: str | None = None,
        classification: str | None = None,
        case_id: str | None = None,
        critical: bool | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page:
        with self.db.session() as s:
            run = self._run_row(s, project_id, run_id)
            q = select(EvaluationResultRow).where(
                EvaluationResultRow.project_id == project_id, EvaluationResultRow.run_pk == run.id
            )
            if side:
                q = q.where(EvaluationResultRow.side == side)
            if status:
                q = q.where(EvaluationResultRow.status == status)
            if classification:
                q = q.where(EvaluationResultRow.classification == classification)
            if case_id:
                q = q.where(EvaluationResultRow.case_id == case_id)
            if critical is not None:
                q = q.where(EvaluationResultRow.critical.is_(critical))
            if cursor:
                q = q.where(EvaluationResultRow.id > int(cursor))
            total = s.execute(select(func.count()).select_from(q.subquery())).scalar_one()
            rows = list(s.execute(q.order_by(EvaluationResultRow.id).limit(_limit(limit) + 1)).scalars())
            more = len(rows) > _limit(limit)
            rows = rows[: _limit(limit)]
            return Page(
                items=[
                    r.detail | {"classification": r.classification, "priority": r.priority, "tags": r.tags}
                    for r in rows
                ],
                next_cursor=str(rows[-1].id) if more and rows else None,
                total=total,
            )

    # assessments and approvals
    def save_assessment(
        self,
        project_id: int,
        run_id: str,
        policy: MigrationPolicy,
        assessment: ReadinessAssessment,
        created_by: str | None,
    ) -> str:
        policy_pk = self.save_policy(project_id, policy)
        assessment_id = _new_id("asm")
        with self.db.session() as s:
            run = self._run_row(s, project_id, run_id)
            s.add(
                ReadinessAssessmentRow(
                    project_id=project_id,
                    assessment_id=assessment_id,
                    run_pk=run.id,
                    policy_pk=policy_pk,
                    status=assessment.status.value,
                    assessment=assessment.model_dump(mode="json"),
                    created_by=created_by,
                )
            )
        return assessment_id

    def list_assessments(self, project_id: int, run_id: str) -> list[ReadinessAssessment]:
        with self.db.session() as s:
            run = self._run_row(s, project_id, run_id)
            rows = s.execute(
                select(ReadinessAssessmentRow.assessment)
                .where(ReadinessAssessmentRow.project_id == project_id, ReadinessAssessmentRow.run_pk == run.id)
                .order_by(ReadinessAssessmentRow.id.desc())
                .limit(50)
            ).scalars()
            return [ReadinessAssessment.model_validate(a) for a in rows]

    def add_approval(self, project_id: int, run_id: str, user: UserInfo, comment: str | None) -> Approval:
        with self.db.session() as s:
            run = self._run_row(s, project_id, run_id)
            if not run.sealed or run.digest is None:
                raise ValidationError("only completed (sealed) runs can be approved")
            label = user.display_name or user.email
            created = _insert_ignore(
                s,
                ApprovalRow.__table__,
                [
                    {
                        "project_id": project_id,
                        "run_pk": run.id,
                        "user_id": user.id,
                        "approved_by": label,
                        "report_digest": run.digest,
                        "comment": comment,
                        "created_at": utcnow(),
                    }
                ],
                ["run_pk", "user_id"],
            )
            if not created:
                raise ConflictError("you already approved this run")
            return Approval(approved_by=label, approved_at=utcnow(), report_digest=run.digest, comment=comment)

    def approvals(self, project_id: int, run_id: str) -> list[Approval]:
        with self.db.session() as s:
            run = self._run_row(s, project_id, run_id)
            rows = s.execute(
                select(ApprovalRow).where(ApprovalRow.project_id == project_id, ApprovalRow.run_pk == run.id)
            ).scalars()
            return [
                Approval(
                    approved_by=r.approved_by,
                    approved_at=r.created_at,
                    report_digest=r.report_digest,
                    comment=r.comment,
                )
                for r in rows
            ]

    # comparisons
    def save_comparison(
        self,
        project_id: int,
        baseline_run_id: str,
        candidate_run_id: str,
        side: str,
        result: dict[str, Any],
        created_by: str | None,
    ) -> str:
        comparison_id = _new_id("cmp")
        with self.db.session() as s:
            s.add(
                ComparisonReportRow(
                    project_id=project_id,
                    comparison_id=comparison_id,
                    baseline_run_pk=self._run_row(s, project_id, baseline_run_id).id,
                    candidate_run_pk=self._run_row(s, project_id, candidate_run_id).id,
                    side=side,
                    result=result,
                    created_by=created_by,
                )
            )
        return comparison_id

    def get_comparison(self, project_id: int, comparison_id: str) -> dict[str, Any]:
        with self.db.session() as s:
            row = s.execute(
                select(ComparisonReportRow).where(
                    ComparisonReportRow.project_id == project_id, ComparisonReportRow.comparison_id == comparison_id
                )
            ).scalar_one_or_none()
            if row is None:
                raise NotFoundError("comparison not found")
            return {"comparison_id": row.comparison_id, "created_at": row.created_at, "result": row.result}

    def list_comparisons(self, project_id: int, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.session() as s:
            rows = s.execute(
                select(ComparisonReportRow)
                .where(ComparisonReportRow.project_id == project_id)
                .order_by(ComparisonReportRow.id.desc())
                .limit(_limit(limit))
            ).scalars()
            return [
                {
                    "comparison_id": r.comparison_id,
                    "created_at": r.created_at,
                    "baseline_run_id": r.result.get("baseline_run_id"),
                    "candidate_run_id": r.result.get("candidate_run_id"),
                    "regressions": len(r.result.get("regressions", [])),
                    "improvements": len(r.result.get("improvements", [])),
                }
                for r in rows
            ]

    # retention
    def purge_expired(self, default_days: int | None, now: datetime | None = None) -> int:
        """Delete runs (and their evidence) older than the project's or the default retention."""
        now = now or utcnow()
        removed = 0
        with self.db.session() as s:
            projects = s.execute(select(Project.id, Project.retention_days)).all()
            for project_id, days in projects:
                keep_days = days if days is not None else default_days
                if keep_days is None:
                    continue
                cutoff = now - timedelta(days=keep_days)
                run_pks = list(
                    s.execute(
                        select(EvaluationRunRow.id).where(
                            EvaluationRunRow.project_id == project_id, EvaluationRunRow.created_at < cutoff
                        )
                    ).scalars()
                )
                if not run_pks:
                    continue
                result_pks = select(EvaluationResultRow.id).where(EvaluationResultRow.run_pk.in_(run_pks))
                s.execute(delete(ToolCallResultRow).where(ToolCallResultRow.result_pk.in_(result_pks)))
                s.execute(delete(EvaluationResultRow).where(EvaluationResultRow.run_pk.in_(run_pks)))
                s.execute(delete(ProviderResponseRow).where(ProviderResponseRow.run_pk.in_(run_pks)))
                s.execute(delete(ReadinessAssessmentRow).where(ReadinessAssessmentRow.run_pk.in_(run_pks)))
                s.execute(delete(ApprovalRow).where(ApprovalRow.run_pk.in_(run_pks)))
                s.execute(
                    delete(ComparisonReportRow).where(
                        or_(
                            ComparisonReportRow.baseline_run_pk.in_(run_pks),
                            ComparisonReportRow.candidate_run_pk.in_(run_pks),
                        )
                    )
                )
                s.execute(delete(EvaluationRunRow).where(EvaluationRunRow.id.in_(run_pks)))
                removed += len(run_pks)
        return removed


class DbCheckpoint:
    """Checkpoint backed by ``provider_responses`` (the request ledger)."""

    def __init__(self, db: Database, project_id: int, run_id: str) -> None:
        self.db = db
        self.project_id = project_id
        with db.session() as s:
            row = s.execute(
                select(EvaluationRunRow.id).where(
                    EvaluationRunRow.project_id == project_id, EvaluationRunRow.run_id == run_id
                )
            ).scalar_one_or_none()
            if row is None:
                raise NotFoundError("evaluation run not found")
            self.run_pk = int(row)

    def _where(self, key: str) -> Any:
        return and_(ProviderResponseRow.run_pk == self.run_pk, ProviderResponseRow.request_key == key[:300])

    def get(self, key: str) -> tuple[NormalizedResponse, dict[str, Any] | None] | None:
        with self.db.session() as s:
            row = s.execute(select(ProviderResponseRow).where(self._where(key))).scalar_one_or_none()
            if row is None or row.state != "done" or row.response is None:
                return None
            return NormalizedResponse.model_validate(row.response), row.recording

    def started(self, key: str) -> bool:
        with self.db.session() as s:
            return s.execute(select(ProviderResponseRow.id).where(self._where(key))).scalar_one_or_none() is not None

    def mark_started(self, key: str) -> None:
        with self.db.session() as s:
            created = _insert_ignore(
                s,
                ProviderResponseRow.__table__,
                [
                    {
                        "project_id": self.project_id,
                        "run_pk": self.run_pk,
                        "request_key": key[:300],
                        "state": "started",
                        "attempts_started": 1,
                        "created_at": utcnow(),
                    }
                ],
                ["run_pk", "request_key"],
            )
            if not created:
                s.execute(
                    update(ProviderResponseRow)
                    .where(self._where(key))
                    .values(attempts_started=ProviderResponseRow.attempts_started + 1)
                )

    def put(self, key: str, response: NormalizedResponse, recording: dict[str, Any] | None = None) -> None:
        cost = response.provider_metadata.get("estimated_cost")
        with self.db.session() as s:
            s.execute(
                update(ProviderResponseRow)
                .where(self._where(key))
                .values(
                    state="done",
                    response=response.model_dump(mode="json"),
                    recording=recording,
                    estimated_cost=Decimal(str(cost)) if cost is not None else None,
                    completed_at=utcnow(),
                )
            )

    def spent(self) -> Decimal:
        with self.db.session() as s:
            value = s.execute(
                select(func.coalesce(func.sum(ProviderResponseRow.estimated_cost), 0)).where(
                    ProviderResponseRow.run_pk == self.run_pk
                )
            ).scalar_one()
            return Decimal(str(value))


# ------------------------------------------------------------------------------- jobs

JOB_TERMINAL = ("succeeded", "failed", "cancelled")


class JobsRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def idempotency_key(kind: str, *parts: str) -> str:
        return f"{kind}:" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:40]

    def create(
        self,
        project_id: int | None,
        kind: str,
        idempotency_key: str,
        params: dict[str, Any],
        created_by: str | None = None,
        max_attempts: int = 3,
    ) -> tuple[JobInfo, bool]:
        job_id = _new_id("job")
        with self.db.session() as s:
            created = _insert_ignore(
                s,
                JobRow.__table__,
                [
                    {
                        "job_id": job_id,
                        "project_id": project_id,
                        "kind": kind,
                        "idempotency_key": idempotency_key,
                        "status": "queued",
                        "params": params,
                        "attempts": 0,
                        "max_attempts": max_attempts,
                        "cancel_requested": False,
                        "created_at": utcnow(),
                        "created_by": created_by,
                    }
                ],
                ["project_id", "idempotency_key"],
            )
            q = select(JobRow).where(JobRow.idempotency_key == idempotency_key)
            q = (
                q.where(JobRow.project_id == project_id)
                if project_id is not None
                else q.where(JobRow.project_id.is_(None))
            )
            row = s.execute(q).scalar_one()
            return JobInfo.model_validate(row), bool(created)

    def get(self, job_id: str, project_id: int | None = None) -> JobInfo:
        with self.db.session() as s:
            q = select(JobRow).where(JobRow.job_id == job_id)
            if project_id is not None:
                q = q.where(JobRow.project_id == project_id)
            row = s.execute(q).scalar_one_or_none()
            if row is None:
                raise NotFoundError(f"job {job_id} not found")
            return JobInfo.model_validate(row)

    def claim(self, job_id: str) -> JobInfo | None:
        """Atomically move a queued job to running. Returns None when it must not run."""
        with self.db.session() as s:
            result = s.execute(
                update(JobRow)
                .where(
                    JobRow.job_id == job_id,
                    JobRow.status.in_(("queued", "retrying")),
                    JobRow.cancel_requested.is_(False),
                    JobRow.attempts < JobRow.max_attempts,
                )
                .values(status="running", attempts=JobRow.attempts + 1, started_at=utcnow())
            )
            if not result.rowcount:  # type: ignore[attr-defined]
                row = s.execute(select(JobRow).where(JobRow.job_id == job_id)).scalar_one_or_none()
                if row is not None and row.cancel_requested and row.status not in JOB_TERMINAL:
                    row.status, row.finished_at = "cancelled", utcnow()
                return None
            return JobInfo.model_validate(s.execute(select(JobRow).where(JobRow.job_id == job_id)).scalar_one())

    def succeed(self, job_id: str, result_ref: str | None) -> None:
        self._finish(job_id, "succeeded", result_ref=result_ref)

    def fail(self, job_id: str, code: str, message: str, *, retryable: bool) -> str:
        with self.db.session() as s:
            row = s.execute(select(JobRow).where(JobRow.job_id == job_id)).scalar_one()
            status = (
                "retrying" if retryable and row.attempts < row.max_attempts and not row.cancel_requested else "failed"
            )
            row.status, row.error_code, row.error_message = status, code[:64], message[:500]
            if status == "failed":
                row.finished_at = utcnow()
                if row.started_at:
                    row.duration_ms = (row.finished_at - row.started_at).total_seconds() * 1000
            return status

    def request_cancel(self, job_id: str, project_id: int) -> JobInfo:
        with self.db.session() as s:
            row = s.execute(
                select(JobRow).where(JobRow.job_id == job_id, JobRow.project_id == project_id)
            ).scalar_one_or_none()
            if row is None:
                raise NotFoundError(f"job {job_id} not found")
            if row.status not in JOB_TERMINAL:
                row.cancel_requested = True
                if row.status in ("queued", "retrying"):
                    row.status, row.finished_at = "cancelled", utcnow()
            s.flush()
            return JobInfo.model_validate(row)

    def is_cancel_requested(self, job_id: str) -> bool:
        with self.db.session() as s:
            return bool(s.execute(select(JobRow.cancel_requested).where(JobRow.job_id == job_id)).scalar_one_or_none())

    def _finish(self, job_id: str, status: str, result_ref: str | None = None) -> None:
        with self.db.session() as s:
            row = s.execute(select(JobRow).where(JobRow.job_id == job_id)).scalar_one()
            row.status, row.result_ref, row.finished_at = status, result_ref, utcnow()
            row.error_code = row.error_message = None
            if row.started_at:
                row.duration_ms = (row.finished_at - row.started_at).total_seconds() * 1000

    def mark_cancelled(self, job_id: str) -> None:
        self._finish(job_id, "cancelled")


# ------------------------------------------------------------------------------ audit


class AuditRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def record(
        self,
        actor: str,
        action: str,
        *,
        organization_id: int | None = None,
        project_id: int | None = None,
        target: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        with self.db.session() as s:
            s.add(
                AuditLog(
                    actor=actor[:200],
                    action=action[:64],
                    organization_id=organization_id,
                    project_id=project_id,
                    target=target[:300] if target else None,
                    details=details or {},
                )
            )

    def list(self, project_id: int, limit: int = 100) -> list[dict[str, Any]]:
        with self.db.session() as s:
            rows = s.execute(
                select(AuditLog)
                .where(AuditLog.project_id == project_id)
                .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                .limit(min(limit, 500))
            ).scalars()
            return [
                {
                    "actor": r.actor,
                    "action": r.action,
                    "target": r.target,
                    "details": r.details,
                    "created_at": r.created_at,
                }
                for r in rows
            ]
