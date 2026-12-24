"""Migration readiness policies and assessments.

Thresholds are *your* acceptance criteria; the package ships no recommended values. Rates are
fractions (0.95 = 95 %); latency and cost limits are percentages relative to the source.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .._util import fingerprint


class ReadinessStatus(StrEnum):
    READY = "READY"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    BLOCKED = "BLOCKED"
    INCONCLUSIVE = "INCONCLUSIVE"


def _rate() -> Any:
    return Field(default=None, ge=0, le=1)


class MigrationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "default"
    version: str = "1"
    minimum_pass_rate: float | None = _rate()
    maximum_pass_rate_drop: float | None = Field(default=None, ge=0, le=100)  # percentage points vs source
    minimum_schema_pass_rate: float | None = _rate()
    minimum_tool_pass_rate: float | None = _rate()
    maximum_error_rate: float | None = _rate()
    maximum_timeout_rate: float | None = _rate()
    maximum_latency_regression_percent: float | None = Field(default=None, ge=0)
    maximum_p95_latency_ms: float | None = Field(default=None, gt=0)
    maximum_cost_increase_percent: float | None = None
    minimum_judge_pass_rate: float | None = _rate()
    require_all_critical_tests: bool = True
    require_complete_run: bool = True
    require_complete_pricing: bool = True
    minimum_paired_cases: int = Field(default=1, ge=1)
    block_on_incompatible: bool = True
    inconclusive_latency: Literal["warning", "missing_evidence"] = "warning"
    require_human_approval: bool = False

    def fingerprint(self) -> str:
        return fingerprint(self.model_dump(mode="json"))


CriterionStatus = Literal["met", "not_met", "missing_evidence", "not_configured"]


class CriterionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: CriterionStatus
    observed: Any = None
    threshold: Any = None
    blocking: bool = True
    message: str


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved_by: str = Field(min_length=1, max_length=200)
    approved_at: datetime
    report_digest: str
    comment: str | None = Field(default=None, max_length=2000)


class ReadinessAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ReadinessStatus
    run_id: str
    report_digest: str | None
    policy_name: str
    policy_version: str
    policy_fingerprint: str
    assessed_at: datetime
    criteria: list[CriterionResult] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    approvals: list[Approval] = Field(default_factory=list)
    disclaimer: str = (
        "READY means the target met the configured criteria on the recorded test conditions. It does not "
        "guarantee future production behaviour, and no production configuration was changed."
    )
