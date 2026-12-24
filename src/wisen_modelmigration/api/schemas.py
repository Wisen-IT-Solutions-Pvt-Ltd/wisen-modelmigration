"""API request and response models."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models.configuration import MigrationConfig
from ..models.datasets import MigrationDataset
from ..models.policies import MigrationPolicy
from ..storage.repositories import ApiKeyInfo, ProjectInfo


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HealthResponse(BaseModel):
    status: str
    version: str


class ReadyResponse(BaseModel):
    status: str
    database: str
    schema_revision: str | None
    queue: str


class LoginRequest(_In):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class LoginResponse(BaseModel):
    token: str
    expires_at: datetime
    user: dict[str, Any]


class ProjectWithRole(BaseModel):
    project: ProjectInfo
    role: str | None


class MeResponse(BaseModel):
    user: dict[str, Any] | None
    api_key_project: str | None = None
    projects: list[ProjectWithRole]


class CreateProjectRequest(_In):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    name: str = Field(min_length=1, max_length=200)
    retention_days: int | None = Field(default=None, ge=1, le=3650)


class UpdateProjectRequest(_In):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    content_capture: Literal["full", "redacted", "metadata_only"] | None = None
    live_evaluations_enabled: bool | None = None
    max_live_budget_usd: Decimal | None = Field(default=None, ge=0)


class MemberRequest(_In):
    user_id: int
    role: Literal["viewer", "evaluator", "project_admin"]


class CreateUserRequest(_In):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=1024)
    display_name: str | None = Field(default=None, max_length=200)
    org_role: Literal["member", "org_admin"] = "member"


class CreateKeyRequest(_In):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[Literal["read", "evaluate", "manage"]] = ["read"]
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class CreatedKeyResponse(BaseModel):
    key: str = Field(description="Shown once. Store it securely.")
    info: ApiKeyInfo


class CreateMigrationRequest(_In):
    config: MigrationConfig


class CreateDatasetRequest(_In):
    dataset: MigrationDataset


class CreateEvaluationRequest(_In):
    migration_id: str
    dataset_id: str
    mode: Literal["offline", "live"] = "offline"
    recordings: dict[str, Any] | None = None
    budget_usd: Decimal | None = Field(default=None, gt=0)
    max_requests: int | None = Field(default=None, ge=1, le=1_000_000)
    repetitions: int | None = Field(default=None, ge=1, le=100)
    idempotency_key: str | None = Field(default=None, max_length=100)


class AssessRequest(_In):
    policy: MigrationPolicy | None = None


class ApproveRequest(_In):
    comment: str | None = Field(default=None, max_length=2000)


class CreateComparisonRequest(_In):
    baseline_run_id: str
    candidate_run_id: str
    side: Literal["source", "target"] = "target"
    allow_dataset_change: bool = False


class JobResponse(BaseModel):
    job_id: str
    kind: str
    status: str
    result_ref: str | None = None
    error_code: str | None = None
    attempts: int
    created_at: datetime
    finished_at: datetime | None = None


class PageResponse(BaseModel):
    items: list[Any]
    next_cursor: str | None = None
    total: int | None = None
