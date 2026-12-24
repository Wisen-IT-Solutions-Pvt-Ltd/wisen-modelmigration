"""Evaluation results, paired comparisons, run summaries and provenance."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..compatibility.analyzer import CompatibilityReport
from ..metrics.latency import LatencyComparison, LatencyStats
from ..metrics.pricing import CostComparison, CostEstimate
from ..metrics.statistics import Interval, McNemarResult
from ..metrics.usage import UsageTotals
from .responses import NormalizedResponse, Side


class EvaluationStatus(StrEnum):
    PASS = "PASS"  # noqa: S105 - a verdict, not a password
    FAIL = "FAIL"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"
    INCONCLUSIVE = "INCONCLUSIVE"


Category = Literal["output", "structured", "tool", "custom", "judge", "response"]
FailureDomain = Literal["model_behavior", "provider", "evaluator", "infrastructure"]


class EvaluationResult(BaseModel):
    """One evaluator's verdict on one response."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    evaluator_id: str
    evaluator_version: str = "1"
    category: Category = "output"
    status: EvaluationStatus
    expected: Any = None
    observed: Any = None
    reason: str | None = None
    evidence_ref: str | None = None
    critical: bool = False
    weight: float = 1.0
    subjective: bool = False


class StructuredOutcome(BaseModel):
    """The four structured-output conditions, kept separate on purpose."""

    model_config = ConfigDict(extra="forbid")

    constraint_requested: bool  # 1. the provider was asked to enforce a schema
    parsed: bool | None = None  # 2. the output parses as JSON
    schema_valid: bool | None = None  # 3. it validates against the schema
    business_rules_passed: bool | None = None  # 4. application assertions on the content pass
    missing_fields: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class SideCaseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    side: Side
    repetition: int = 0
    status: EvaluationStatus
    failure_domain: FailureDomain | None = None
    critical: bool = False
    evaluations: list[EvaluationResult] = Field(default_factory=list)
    structured: StructuredOutcome | None = None
    tool_conformant: bool | None = None
    response: NormalizedResponse

    @property
    def failed_evaluators(self) -> list[str]:
        return [e.evaluator_id for e in self.evaluations if e.status == EvaluationStatus.FAIL]


PairClass = Literal["both_pass", "source_only_pass", "target_only_pass", "both_fail", "incomplete"]


class PairedCaseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    repetition: int = 0
    tags: list[str] = Field(default_factory=list)
    priority: str = "medium"
    source: SideCaseResult
    target: SideCaseResult
    classification: PairClass


class SideSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    results: int
    passed: int = 0
    failed: int = 0
    errored: int = 0
    skipped: int = 0
    inconclusive: int = 0
    pass_rate: float | None = None  # passed / (passed + failed); errors are reported separately
    pass_rate_interval: Interval | None = None
    weighted_pass_rate: float | None = None
    critical_failures: list[str] = Field(default_factory=list)
    provider_errors: int = 0
    evaluator_errors: int = 0
    infrastructure_errors: int = 0
    error_rate: float | None = None  # provider errors / requests sent
    timeout_rate: float | None = None
    outcomes: dict[str, int] = Field(default_factory=dict)
    error_kinds: dict[str, int] = Field(default_factory=dict)
    schema_cases: int = 0
    schema_parsed: int = 0
    schema_valid: int = 0
    schema_pass_rate: float | None = None
    schema_requested_with_provider: int = 0
    field_omissions: dict[str, int] = Field(default_factory=dict)
    tool_cases: int = 0
    tool_conformant: int = 0
    tool_pass_rate: float | None = None
    refusals: int = 0
    truncations: int = 0
    latency: LatencyStats = Field(default_factory=lambda: LatencyStats(count=0))
    retries: int = 0
    usage: UsageTotals = Field(default_factory=UsageTotals)
    cost: CostEstimate | None = None
    per_case_pass_rates: dict[str, float] = Field(default_factory=dict)
    pass_rate_variance: float | None = None


class ComparisonSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paired_cases: int
    pass_rate_change: float | None = None  # target - source, percentage points
    both_pass: int = 0
    source_only_pass: int = 0
    target_only_pass: int = 0
    both_fail: int = 0
    incomplete_pairs: int = 0
    mcnemar: McNemarResult | None = None
    latency: LatencyComparison | None = None
    cost: CostComparison | None = None
    regressed_cases: list[str] = Field(default_factory=list)
    improved_cases: list[str] = Field(default_factory=list)


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    package_version: str
    python_version: str
    sdk_versions: dict[str, str | None] = Field(default_factory=dict)
    mode: Literal["offline", "live"]
    started_at: datetime
    completed_at: datetime | None = None
    migration_name: str
    config_version: str
    config_fingerprint: str
    dataset_name: str
    dataset_version: str
    dataset_fingerprint: str
    case_count: int
    evaluator_versions: dict[str, str] = Field(default_factory=dict)
    prompt_adaptation: str | None = None
    source_request: dict[str, Any] = Field(default_factory=dict)
    target_request: dict[str, Any] = Field(default_factory=dict)
    retry_policy: dict[str, Any] = Field(default_factory=dict)
    concurrency: dict[str, Any] = Field(default_factory=dict)
    execution_order: str
    seed: int | None = None
    repetitions: int = 1
    pricing_snapshot: str | None = None
    recordings_fingerprint: str | None = None
    content_capture: str = "full"
    notes: list[str] = Field(default_factory=list)


RunStatus = Literal["completed", "incomplete", "cancelled", "failed"]


class EvaluationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    run_id: str
    migration_name: str
    mode: Literal["offline", "live"]
    status: RunStatus
    stop_reason: str | None = None
    source: str
    target: str
    compatibility: CompatibilityReport | None = None
    results: list[PairedCaseResult] = Field(default_factory=list)
    source_summary: SideSummary
    target_summary: SideSummary
    comparison: ComparisonSummary
    warnings: list[str] = Field(default_factory=list)
    limits: dict[str, Any] = Field(default_factory=dict)
    provenance: Provenance
    digest: str | None = None

    @property
    def summary(self) -> str:
        from ..reports.text import render_summary

        return render_summary(self)

    def case_ids(self) -> list[str]:
        return sorted({r.case_id for r in self.results})
