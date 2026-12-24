"""Regression detection between two evaluation runs.

Runs are compared case by case (by test-case ID) on one side (the target by default). Two runs
over different datasets are refused unless you pass an explicit ``case_mapping`` or
``allow_dataset_change=True``; differences in dataset, evaluator or configuration versions are
always reported. Findings describe observed changes - they do not claim a cause.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..exceptions import UnsupportedComparisonError
from ..models.results import EvaluationReport, EvaluationStatus, PairedCaseResult, SideCaseResult

Classification = Literal["regression", "improvement", "no_change", "inconclusive"]
S = EvaluationStatus


class CaseChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    baseline_case_id: str
    classification: Classification
    kind: str  # pass_fail | structured_output | tool_calls | error_pattern
    baseline: Any = None
    candidate: Any = None
    detail: str
    critical: bool = False


class MetricChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: str
    baseline: float | None
    candidate: float | None
    change: float | None
    classification: Classification
    note: str | None = None


class RunComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_run_id: str
    candidate_run_id: str
    side: Literal["source", "target"]
    baseline_label: str
    candidate_label: str
    dataset_changed: bool
    config_changed: bool
    evaluator_versions_changed: list[str] = Field(default_factory=list)
    compared_cases: int
    only_in_baseline: list[str] = Field(default_factory=list)
    only_in_candidate: list[str] = Field(default_factory=list)
    regressions: list[CaseChange] = Field(default_factory=list)
    improvements: list[CaseChange] = Field(default_factory=list)
    unchanged: int = 0
    inconclusive: list[CaseChange] = Field(default_factory=list)
    metrics: list[MetricChange] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    disclaimer: str = "Observed differences only; this comparison does not establish their cause."


def _side(pair: PairedCaseResult, side: str) -> SideCaseResult:
    return pair.source if side == "source" else pair.target


def _rates(report: EvaluationReport, side: str) -> dict[str, list[SideCaseResult]]:
    out: dict[str, list[SideCaseResult]] = defaultdict(list)
    for pair in report.results:
        out[pair.case_id].append(_side(pair, side))
    return out


def _pass_rate(results: list[SideCaseResult]) -> float | None:
    verdicts = [r for r in results if r.status in (S.PASS, S.FAIL)]
    return sum(r.status == S.PASS for r in verdicts) / len(verdicts) if verdicts else None


def _all(results: list[SideCaseResult], getter: Any) -> bool | None:
    values = [getter(r) for r in results]
    values = [v for v in values if v is not None]
    return all(values) if values else None


def _metric(
    name: str,
    base: float | None,
    cand: float | None,
    *,
    higher_is_better: bool,
    tolerance: float = 0.0,
    conclusive: bool = True,
    note: str | None = None,
) -> MetricChange:
    if base is None or cand is None:
        return MetricChange(
            metric=name,
            baseline=base,
            candidate=cand,
            change=None,
            classification="inconclusive",
            note=note or "missing on one side",
        )
    change = cand - base
    if not conclusive:
        cls: Classification = "inconclusive"
    elif abs(change) <= tolerance:
        cls = "no_change"
    elif (change > 0) == higher_is_better:
        cls = "improvement"
    else:
        cls = "regression"
    return MetricChange(metric=name, baseline=base, candidate=cand, change=change, classification=cls, note=note)


def compare_runs(
    baseline_run: EvaluationReport,
    candidate_run: EvaluationReport,
    *,
    side: Literal["source", "target"] = "target",
    case_mapping: dict[str, str] | None = None,
    allow_dataset_change: bool = False,
    latency_tolerance_percent: float = 10.0,
    min_latency_samples: int = 20,
) -> RunComparison:
    """Compare a candidate run with a baseline run. ``case_mapping`` maps candidate IDs to baseline IDs."""
    bp, cp = baseline_run.provenance, candidate_run.provenance
    dataset_changed = bp.dataset_fingerprint != cp.dataset_fingerprint
    if dataset_changed and case_mapping is None and not allow_dataset_change:
        raise UnsupportedComparisonError(
            "the runs used different datasets; pass case_mapping or allow_dataset_change=True to compare them"
        )
    notes: list[str] = []
    if dataset_changed:
        notes.append(
            f"Dataset changed: {bp.dataset_name}@{bp.dataset_version} -> {cp.dataset_name}@{cp.dataset_version}."
        )
    config_changed = bp.config_fingerprint != cp.config_fingerprint
    if config_changed:
        notes.append("Migration configuration changed between the runs.")
    evaluator_changes = sorted(
        k
        for k in set(bp.evaluator_versions) | set(cp.evaluator_versions)
        if bp.evaluator_versions.get(k) != cp.evaluator_versions.get(k)
    )
    if evaluator_changes:
        notes.append("Evaluator versions changed: " + ", ".join(evaluator_changes))
    if bp.mode != cp.mode:
        notes.append(f"Run modes differ ({bp.mode} vs {cp.mode}).")

    base = _rates(baseline_run, side)
    cand = _rates(candidate_run, side)
    mapping = case_mapping or {cid: cid for cid in cand}
    mapped = {c: b for c, b in mapping.items() if c in cand and b in base}
    only_candidate = sorted(set(cand) - set(mapped))
    only_baseline = sorted(set(base) - set(mapped.values()))

    regressions: list[CaseChange] = []
    improvements: list[CaseChange] = []
    inconclusive: list[CaseChange] = []
    unchanged = 0
    for cid, bid in sorted(mapped.items()):
        b, c = base[bid], cand[cid]
        critical = any(r.critical for r in c)
        br, cr = _pass_rate(b), _pass_rate(c)
        changes: list[CaseChange] = []
        if br is None or cr is None:
            inconclusive.append(
                CaseChange(
                    case_id=cid,
                    baseline_case_id=bid,
                    classification="inconclusive",
                    kind="pass_fail",
                    baseline=br,
                    candidate=cr,
                    detail="no PASS/FAIL verdict on one side",
                    critical=critical,
                )
            )
            continue
        if cr < br:
            changes.append(
                CaseChange(
                    case_id=cid,
                    baseline_case_id=bid,
                    classification="regression",
                    kind="pass_fail",
                    baseline=br,
                    candidate=cr,
                    detail=f"pass rate {br:.0%} -> {cr:.0%}",
                    critical=critical,
                )
            )
        elif cr > br:
            changes.append(
                CaseChange(
                    case_id=cid,
                    baseline_case_id=bid,
                    classification="improvement",
                    kind="pass_fail",
                    baseline=br,
                    candidate=cr,
                    detail=f"pass rate {br:.0%} -> {cr:.0%}",
                    critical=critical,
                )
            )
        bs = _all(b, lambda r: r.structured.schema_valid if r.structured else None)
        cs = _all(c, lambda r: r.structured.schema_valid if r.structured else None)
        if bs is True and cs is False:
            changes.append(
                CaseChange(
                    case_id=cid,
                    baseline_case_id=bid,
                    classification="regression",
                    kind="structured_output",
                    baseline=bs,
                    candidate=cs,
                    detail="structured output no longer validates",
                    critical=critical,
                )
            )
        bt = _all(b, lambda r: r.tool_conformant)
        ct = _all(c, lambda r: r.tool_conformant)
        if bt is True and ct is False:
            changes.append(
                CaseChange(
                    case_id=cid,
                    baseline_case_id=bid,
                    classification="regression",
                    kind="tool_calls",
                    baseline=bt,
                    candidate=ct,
                    detail="tool calls no longer conform",
                    critical=critical,
                )
            )
        elif bt is False and ct is True:
            changes.append(
                CaseChange(
                    case_id=cid,
                    baseline_case_id=bid,
                    classification="improvement",
                    kind="tool_calls",
                    baseline=bt,
                    candidate=ct,
                    detail="tool calls now conform",
                    critical=critical,
                )
            )
        b_err = Counter(r.response.error.kind for r in b if r.response.error)
        c_err = Counter(r.response.error.kind for r in c if r.response.error)
        new_kinds = sorted(set(c_err) - set(b_err))
        if new_kinds:
            changes.append(
                CaseChange(
                    case_id=cid,
                    baseline_case_id=bid,
                    classification="regression",
                    kind="error_pattern",
                    baseline=dict(b_err),
                    candidate=dict(c_err),
                    detail="new provider error kinds: " + ", ".join(new_kinds),
                    critical=critical,
                )
            )
        if not changes:
            unchanged += 1
        for ch in changes:
            (regressions if ch.classification == "regression" else improvements).append(ch)

    bs_, cs_ = (
        (baseline_run.source_summary, candidate_run.source_summary)
        if side == "source"
        else (baseline_run.target_summary, candidate_run.target_summary)
    )
    lat_ok = bs_.latency.count >= min_latency_samples and cs_.latency.count >= min_latency_samples
    lat_note = None if lat_ok else f"fewer than {min_latency_samples} latency samples on one side"
    tol = None
    if bs_.latency.median_ms is not None:
        tol = bs_.latency.median_ms * latency_tolerance_percent / 100
    metrics = [
        _metric("pass_rate", bs_.pass_rate, cs_.pass_rate, higher_is_better=True),
        _metric("schema_pass_rate", bs_.schema_pass_rate, cs_.schema_pass_rate, higher_is_better=True),
        _metric("tool_pass_rate", bs_.tool_pass_rate, cs_.tool_pass_rate, higher_is_better=True),
        _metric("error_rate", bs_.error_rate, cs_.error_rate, higher_is_better=False),
        _metric("timeout_rate", bs_.timeout_rate, cs_.timeout_rate, higher_is_better=False),
        _metric(
            "median_latency_ms",
            bs_.latency.median_ms,
            cs_.latency.median_ms,
            higher_is_better=False,
            tolerance=tol or 0.0,
            conclusive=lat_ok,
            note=lat_note,
        ),
        _metric(
            "p95_latency_ms",
            bs_.latency.p95_ms,
            cs_.latency.p95_ms,
            higher_is_better=False,
            tolerance=(bs_.latency.p95_ms or 0) * latency_tolerance_percent / 100,
            conclusive=lat_ok,
            note=lat_note,
        ),
    ]
    b_cost = bs_.cost.amount if bs_.cost and bs_.cost.complete else None
    c_cost = cs_.cost.amount if cs_.cost and cs_.cost.complete else None
    if b_cost is not None and c_cost is not None and bs_.results and cs_.results:
        metrics.append(
            _metric(
                "cost_per_result",
                float(b_cost) / bs_.results,
                float(c_cost) / cs_.results,
                higher_is_better=False,
                note="estimated from pricing snapshots",
            )
        )
    else:
        metrics.append(
            MetricChange(
                metric="cost_per_result",
                baseline=None,
                candidate=None,
                change=None,
                classification="inconclusive",
                note="complete cost estimates are not available for both runs",
            )
        )
    if bp.pricing_snapshot != cp.pricing_snapshot:
        notes.append("Pricing snapshots differ; cost changes may reflect price changes.")

    return RunComparison(
        baseline_run_id=baseline_run.run_id,
        candidate_run_id=candidate_run.run_id,
        side=side,
        baseline_label=baseline_run.target if side == "target" else baseline_run.source,
        candidate_label=candidate_run.target if side == "target" else candidate_run.source,
        dataset_changed=dataset_changed,
        config_changed=config_changed,
        evaluator_versions_changed=evaluator_changes,
        compared_cases=len(mapped),
        only_in_baseline=only_baseline,
        only_in_candidate=only_candidate,
        regressions=regressions,
        improvements=improvements,
        unchanged=unchanged,
        inconclusive=inconclusive,
        metrics=metrics,
        notes=notes,
    )
