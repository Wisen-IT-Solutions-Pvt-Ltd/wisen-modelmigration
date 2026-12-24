"""Summaries over side results and paired comparisons."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence

from ..metrics.latency import compare_latency, latency_stats
from ..metrics.pricing import CostComparison, PricingSnapshot, compare_costs, estimate_cost
from ..metrics.statistics import mcnemar, variance, wilson_interval
from ..metrics.usage import sum_usage
from ..models.configuration import ModelTarget
from ..models.datasets import MigrationDataset
from ..models.results import (
    ComparisonSummary,
    EvaluationStatus,
    PairClass,
    PairedCaseResult,
    SideCaseResult,
    SideSummary,
)

S = EvaluationStatus


def _rate(num: int, den: int) -> float | None:
    return num / den if den else None


def summarize_side(
    results: Sequence[SideCaseResult],
    *,
    target: ModelTarget,
    dataset: MigrationDataset | None = None,
    pricing: PricingSnapshot | None = None,
) -> SideSummary:
    counts = Counter(r.status for r in results)
    passed, failed = counts[S.PASS], counts[S.FAIL]
    sent = [r for r in results if r.response.outcome != "skipped"]
    received = [r for r in sent if r.response.outcome != "provider_error"]
    provider_errors = [r for r in results if r.failure_domain == "provider"]
    error_kinds = Counter(r.response.error.kind for r in provider_errors if r.response.error)
    weights = {c.id: c.weight for c in dataset.cases} if dataset else {}
    w_pass = sum(weights.get(r.case_id, 1.0) for r in results if r.status == S.PASS)
    w_total = sum(weights.get(r.case_id, 1.0) for r in results if r.status in (S.PASS, S.FAIL))
    critical_failures = sorted({r.case_id for r in results if r.critical and r.status in (S.FAIL, S.ERROR)})

    structured = [r for r in received if r.structured is not None]
    omissions: Counter[str] = Counter()
    for r in structured:
        assert r.structured is not None
        omissions.update(r.structured.missing_fields)
    tool_results = [r for r in received if r.tool_conformant is not None]

    per_case: dict[str, list[bool]] = defaultdict(list)
    for r in results:
        if r.status in (S.PASS, S.FAIL):
            per_case[r.case_id].append(r.status == S.PASS)
    per_case_rates = {k: sum(v) / len(v) for k, v in per_case.items()}
    repeated = any(len(v) > 1 for v in per_case.values())

    usage = sum_usage(r.response.usage for r in received)
    cost = None
    if pricing is not None:
        cost = estimate_cost(
            usage,
            pricing.price_for(target.provider, target.model),
            model=target.label,
            currency=pricing.currency,
            snapshot=pricing.label,
        )
    return SideSummary(
        label=target.label,
        results=len(results),
        passed=passed,
        failed=failed,
        errored=counts[S.ERROR],
        skipped=counts[S.SKIPPED],
        inconclusive=counts[S.INCONCLUSIVE],
        pass_rate=_rate(passed, passed + failed),
        pass_rate_interval=wilson_interval(passed, passed + failed),
        weighted_pass_rate=(w_pass / w_total) if w_total else None,
        critical_failures=critical_failures,
        provider_errors=len(provider_errors),
        evaluator_errors=sum(1 for r in results if r.failure_domain == "evaluator"),
        infrastructure_errors=sum(1 for r in results if r.failure_domain == "infrastructure"),
        error_rate=_rate(len(provider_errors), len(sent)),
        timeout_rate=_rate(error_kinds.get("timeout", 0), len(sent)),
        outcomes=dict(Counter(r.response.outcome for r in results)),
        error_kinds=dict(error_kinds),
        schema_cases=len(structured),
        schema_parsed=sum(1 for r in structured if r.structured and r.structured.parsed),
        schema_valid=sum(1 for r in structured if r.structured and r.structured.schema_valid),
        schema_pass_rate=_rate(
            sum(1 for r in structured if r.structured and r.structured.schema_valid), len(structured)
        ),
        schema_requested_with_provider=sum(1 for r in structured if r.structured and r.structured.constraint_requested),
        field_omissions=dict(omissions.most_common(50)),
        tool_cases=len(tool_results),
        tool_conformant=sum(1 for r in tool_results if r.tool_conformant),
        tool_pass_rate=_rate(sum(1 for r in tool_results if r.tool_conformant), len(tool_results)),
        refusals=sum(1 for r in received if r.response.outcome == "refusal"),
        truncations=sum(1 for r in received if r.response.outcome == "truncated"),
        latency=latency_stats([r.response.latency_ms for r in received if r.response.latency_ms is not None]),
        retries=sum(max(0, r.response.attempts - 1) for r in sent),
        usage=usage,
        cost=cost,
        per_case_pass_rates=per_case_rates if repeated else {},
        pass_rate_variance=variance(list(per_case_rates.values())) if repeated else None,
    )


def classify_pair(source: SideCaseResult, target: SideCaseResult) -> PairClass:
    if source.status not in (S.PASS, S.FAIL) or target.status not in (S.PASS, S.FAIL):
        return "incomplete"
    if source.status == S.PASS and target.status == S.PASS:
        return "both_pass"
    if source.status == S.PASS:
        return "source_only_pass"
    if target.status == S.PASS:
        return "target_only_pass"
    return "both_fail"


def compare_pairs(
    pairs: Sequence[PairedCaseResult],
    *,
    source: ModelTarget,
    target: ModelTarget,
    pricing: PricingSnapshot | None,
    source_passed: int,
    target_passed: int,
    min_pairs: int = 10,
    min_latency_samples: int = 20,
) -> ComparisonSummary:
    classes = Counter(p.classification for p in pairs)
    verdict_pairs = len(pairs) - classes["incomplete"]
    s_rate = _rate(classes["both_pass"] + classes["source_only_pass"], verdict_pairs)
    t_rate = _rate(classes["both_pass"] + classes["target_only_pass"], verdict_pairs)
    latency_pairs = [
        (p.source.response.latency_ms, p.target.response.latency_ms)
        for p in pairs
        if p.source.response.succeeded and p.target.response.succeeded
    ]
    cost: CostComparison | None = None
    if pricing is not None:
        cost = compare_costs(
            [p.source.response.usage for p in pairs if p.source.response.succeeded],
            [p.target.response.usage for p in pairs if p.target.response.succeeded],
            pricing,
            source_model=source,
            target_model=target,
            source_successes=source_passed,
            target_successes=target_passed,
        )
    return ComparisonSummary(
        paired_cases=len(pairs),
        pass_rate_change=(t_rate - s_rate) * 100 if s_rate is not None and t_rate is not None else None,
        both_pass=classes["both_pass"],
        source_only_pass=classes["source_only_pass"],
        target_only_pass=classes["target_only_pass"],
        both_fail=classes["both_fail"],
        incomplete_pairs=classes["incomplete"],
        mcnemar=mcnemar(classes["source_only_pass"], classes["target_only_pass"], verdict_pairs, min_pairs=min_pairs),
        latency=compare_latency(latency_pairs, min_samples=min_latency_samples),
        cost=cost,
        regressed_cases=sorted({p.case_id for p in pairs if p.classification == "source_only_pass"}),
        improved_cases=sorted({p.case_id for p in pairs if p.classification == "target_only_pass"}),
    )
