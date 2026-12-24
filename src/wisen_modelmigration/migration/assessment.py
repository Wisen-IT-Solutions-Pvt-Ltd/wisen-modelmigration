"""Migration readiness assessment.

The decision is made from explicit criteria, never from a weighted score:

* any blocking criterion **not met** -> ``BLOCKED``;
* otherwise any criterion lacking evidence -> ``INCONCLUSIVE``;
* otherwise any warning -> ``READY_WITH_WARNINGS``;
* otherwise ``READY``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .._util import utcnow
from ..compatibility.analyzer import CompatibilityStatus
from ..models.policies import Approval, CriterionResult, MigrationPolicy, ReadinessAssessment, ReadinessStatus
from ..models.results import EvaluationReport


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _min_rate(name: str, observed: float | None, threshold: float | None, label: str) -> CriterionResult:
    if threshold is None:
        return CriterionResult(name=name, status="not_configured", message=f"{label}: no threshold configured")
    if observed is None:
        return CriterionResult(
            name=name, status="missing_evidence", threshold=threshold, message=f"{label}: no applicable results"
        )
    ok = observed >= threshold
    return CriterionResult(
        name=name,
        status="met" if ok else "not_met",
        observed=observed,
        threshold=threshold,
        message=f"{label} {_pct(observed)} {'>=' if ok else '<'} required {_pct(threshold)}",
    )


def _max_rate(name: str, observed: float | None, threshold: float | None, label: str) -> CriterionResult:
    if threshold is None:
        return CriterionResult(name=name, status="not_configured", message=f"{label}: no threshold configured")
    if observed is None:
        return CriterionResult(
            name=name, status="missing_evidence", threshold=threshold, message=f"{label}: no requests"
        )
    ok = observed <= threshold
    return CriterionResult(
        name=name,
        status="met" if ok else "not_met",
        observed=observed,
        threshold=threshold,
        message=f"{label} {_pct(observed)} {'<=' if ok else '>'} allowed {_pct(threshold)}",
    )


def assess_migration(
    evaluation_report: EvaluationReport,
    policy: MigrationPolicy | dict[str, Any] | None = None,
    *,
    approvals: Iterable[Approval] = (),
    judge_report: Any = None,
) -> ReadinessAssessment:
    """Assess a report against a policy. ``judge_report`` (optional) enables the subjective judge criterion."""
    report = evaluation_report
    if policy is None:
        policy = MigrationPolicy()
    elif isinstance(policy, dict):
        policy = MigrationPolicy.model_validate(policy)
    t, s, cmp = report.target_summary, report.source_summary, report.comparison
    criteria: list[CriterionResult] = []
    warnings: list[str] = []
    recommendations: list[str] = []

    # --- run completeness
    if report.status != "completed":
        criteria.append(
            CriterionResult(
                name="complete_run",
                status="missing_evidence" if policy.require_complete_run else "met",
                blocking=policy.require_complete_run,
                observed=report.status,
                threshold="completed",
                message=f"evaluation run is {report.status}"
                + (f" ({report.stop_reason})" if report.stop_reason else ""),
            )
        )
        if not policy.require_complete_run:
            warnings.append(f"Evaluation run is {report.status}.")
    verdict_pairs = cmp.paired_cases - cmp.incomplete_pairs
    criteria.append(
        CriterionResult(
            name="minimum_paired_cases",
            status="met" if verdict_pairs >= policy.minimum_paired_cases else "missing_evidence",
            observed=verdict_pairs,
            threshold=policy.minimum_paired_cases,
            message=f"{verdict_pairs} paired verdicts (minimum {policy.minimum_paired_cases})",
        )
    )

    # --- compatibility
    compat = report.compatibility
    if compat is not None:
        if compat.status == CompatibilityStatus.INCOMPATIBLE:
            criteria.append(
                CriterionResult(
                    name="compatibility",
                    status="not_met" if policy.block_on_incompatible else "met",
                    blocking=policy.block_on_incompatible,
                    observed=compat.status.value,
                    message="request compatibility analysis found incompatible requirements: "
                    + ", ".join(sorted({i.code for i in compat.by_severity("blocking")})),
                )
            )
            recommendations.append("Resolve the INCOMPATIBLE compatibility findings before re-evaluating.")
        elif compat.status != CompatibilityStatus.COMPATIBLE:
            warnings.append(f"Compatibility status is {compat.status.value}; review the findings.")

    # --- quality
    criteria.append(_min_rate("minimum_pass_rate", t.pass_rate, policy.minimum_pass_rate, "target pass rate"))
    if policy.maximum_pass_rate_drop is not None:
        drop = -cmp.pass_rate_change if cmp.pass_rate_change is not None else None
        if drop is None:
            criteria.append(
                CriterionResult(
                    name="maximum_pass_rate_drop",
                    status="missing_evidence",
                    threshold=policy.maximum_pass_rate_drop,
                    message="no paired verdicts to compare pass rates",
                )
            )
        else:
            ok = drop <= policy.maximum_pass_rate_drop
            criteria.append(
                CriterionResult(
                    name="maximum_pass_rate_drop",
                    status="met" if ok else "not_met",
                    observed=round(drop, 4),
                    threshold=policy.maximum_pass_rate_drop,
                    message=f"pass rate changed by {cmp.pass_rate_change:+.1f} points "
                    f"(allowed drop {policy.maximum_pass_rate_drop} points)",
                )
            )
    criteria.append(
        _min_rate(
            "minimum_schema_pass_rate", t.schema_pass_rate, policy.minimum_schema_pass_rate, "target schema conformance"
        )
    )
    criteria.append(
        _min_rate(
            "minimum_tool_pass_rate", t.tool_pass_rate, policy.minimum_tool_pass_rate, "target tool-call conformance"
        )
    )
    if policy.require_all_critical_tests:
        critical_cases = {p.case_id for p in report.results if p.target.critical}
        if t.critical_failures:
            criteria.append(
                CriterionResult(
                    name="critical_tests",
                    status="not_met",
                    observed=t.critical_failures,
                    message=f"{len(t.critical_failures)} critical case(s) failed or errored on the target: "
                    + ", ".join(t.critical_failures[:10]),
                )
            )
            recommendations.append("Fix the failing critical cases and repeat the evaluation.")
        else:
            untested = sorted(
                p.case_id
                for p in report.results
                if p.target.critical and p.target.status.value in ("SKIPPED", "INCONCLUSIVE")
            )
            criteria.append(
                CriterionResult(
                    name="critical_tests",
                    status="missing_evidence" if untested else "met",
                    observed=len(critical_cases),
                    message=f"critical cases without a verdict: {', '.join(untested)}"
                    if untested
                    else f"all {len(critical_cases)} critical case(s) passed",
                )
            )

    # --- reliability
    criteria.append(
        _max_rate("maximum_error_rate", t.error_rate, policy.maximum_error_rate, "target provider error rate")
    )
    criteria.append(
        _max_rate("maximum_timeout_rate", t.timeout_rate, policy.maximum_timeout_rate, "target timeout rate")
    )

    # --- latency
    lat = cmp.latency
    if policy.maximum_latency_regression_percent is not None:
        change = lat.median_change_percent if lat else None
        if change is None:
            criteria.append(
                CriterionResult(
                    name="maximum_latency_regression",
                    status="missing_evidence",
                    threshold=policy.maximum_latency_regression_percent,
                    message="no paired latency measurements",
                )
            )
        else:
            ok = change <= policy.maximum_latency_regression_percent
            weak = lat is not None and not lat.conclusive
            status = "met" if ok else "not_met"
            if weak and policy.inconclusive_latency == "missing_evidence":
                status = "missing_evidence"
            criteria.append(
                CriterionResult(
                    name="maximum_latency_regression",
                    status=status,
                    observed=round(change, 2),
                    threshold=policy.maximum_latency_regression_percent,
                    message=f"median latency changed by {change:+.1f}% "
                    f"(allowed +{policy.maximum_latency_regression_percent}%)"
                    + (f"; {lat.paired_samples} paired samples" if lat else ""),
                )
            )
            if weak and policy.inconclusive_latency == "warning":
                warnings.append("Latency comparison has too few paired samples to be conclusive.")
    if policy.maximum_p95_latency_ms is not None:
        p95 = t.latency.p95_ms
        if p95 is None:
            criteria.append(
                CriterionResult(
                    name="maximum_p95_latency",
                    status="missing_evidence",
                    threshold=policy.maximum_p95_latency_ms,
                    message="no target latency measurements",
                )
            )
        else:
            ok = p95 <= policy.maximum_p95_latency_ms
            criteria.append(
                CriterionResult(
                    name="maximum_p95_latency",
                    status="met" if ok else "not_met",
                    observed=round(p95, 1),
                    threshold=policy.maximum_p95_latency_ms,
                    message=f"target p95 latency {p95:.0f} ms (allowed {policy.maximum_p95_latency_ms:.0f} ms)",
                )
            )

    # --- cost
    cost = cmp.cost
    if policy.maximum_cost_increase_percent is not None:
        if cost is None or (policy.require_complete_pricing and not cost.complete) or cost.percent_difference is None:
            reason = (
                "no pricing snapshot"
                if cost is None
                else "cost estimate is incomplete: "
                + "; ".join((cost.source_cost.unknown_components + cost.target_cost.unknown_components)[:3])
            )
            criteria.append(
                CriterionResult(
                    name="maximum_cost_increase",
                    status="missing_evidence",
                    threshold=policy.maximum_cost_increase_percent,
                    message=reason,
                )
            )
        else:
            ok = cost.percent_difference <= policy.maximum_cost_increase_percent
            criteria.append(
                CriterionResult(
                    name="maximum_cost_increase",
                    status="met" if ok else "not_met",
                    observed=round(cost.percent_difference, 2),
                    threshold=policy.maximum_cost_increase_percent,
                    message=f"estimated cost changed by {cost.percent_difference:+.1f}% "
                    f"(allowed {policy.maximum_cost_increase_percent:+.1f}%)",
                )
            )
            if not cost.snapshot_verified:
                warnings.append("Cost criterion uses a pricing snapshot not marked as verified.")

    # --- optional subjective judge criterion
    if policy.minimum_judge_pass_rate is not None:
        rates = [x.pass_rate for x in (judge_report.summaries if judge_report else []) if x.side == "target"]
        observed = min((r for r in rates if r is not None), default=None)
        result = _min_rate(
            "minimum_judge_pass_rate", observed, policy.minimum_judge_pass_rate, "target judge pass rate (subjective)"
        )
        criteria.append(result)
        warnings.append("A subjective, model-graded criterion contributes to this decision.")
        if judge_report is not None:
            warnings += judge_report.disclosures

    # --- statistics and data quality warnings
    if cmp.mcnemar is not None and cmp.mcnemar.significant and cmp.source_only_pass > cmp.target_only_pass:
        warnings.append(
            f"The target fails significantly more paired cases than the source (McNemar p={cmp.mcnemar.p_value:.3g})."
        )
    if cmp.mcnemar is not None and not cmp.mcnemar.conclusive:
        warnings.append(
            f"Only {cmp.mcnemar.pairs} paired verdicts: too few to test whether the pass-rate difference "
            "is significant."
        )
    if t.inconclusive:
        warnings.append(f"{t.inconclusive} target result(s) were INCONCLUSIVE.")
    if t.evaluator_errors:
        warnings.append(f"{t.evaluator_errors} target result(s) had evaluator errors (not counted as passes).")
    if s.pass_rate is not None and t.pass_rate is not None and s.pass_rate < 0.5:
        warnings.append("The source itself passes fewer than half the cases; check the dataset expectations.")
    if cmp.regressed_cases:
        warnings.append(f"{len(cmp.regressed_cases)} case(s) pass on the source but fail on the target.")

    # --- human approval
    approval_list = [a for a in approvals if a.report_digest == report.digest]
    if policy.require_human_approval:
        criteria.append(
            CriterionResult(
                name="human_approval",
                status="met" if approval_list else "not_met",
                observed=[a.approved_by for a in approval_list],
                message="approved by " + ", ".join(a.approved_by for a in approval_list)
                if approval_list
                else "the policy requires a recorded human approval of this report",
            )
        )

    blockers = [c.message for c in criteria if c.status == "not_met" and c.blocking]
    missing = [c.message for c in criteria if c.status == "missing_evidence" and c.blocking]
    if blockers:
        status = ReadinessStatus.BLOCKED
    elif missing:
        status = ReadinessStatus.INCONCLUSIVE
        recommendations.append("Collect the missing evidence (complete run, more cases, pricing) and re-assess.")
    elif warnings:
        status = ReadinessStatus.READY_WITH_WARNINGS
    else:
        status = ReadinessStatus.READY
    if blockers:
        recommendations.append("Address the blockers and repeat the evaluation before approving the migration.")
    if status in (ReadinessStatus.READY, ReadinessStatus.READY_WITH_WARNINGS):
        recommendations.append(
            "Roll out gradually and keep monitoring production quality; this assessment covers the tested cases only."
        )
    return ReadinessAssessment(
        status=status,
        run_id=report.run_id,
        report_digest=report.digest,
        policy_name=policy.name,
        policy_version=policy.version,
        policy_fingerprint=policy.fingerprint(),
        assessed_at=utcnow(),
        criteria=criteria,
        blockers=blockers,
        warnings=list(dict.fromkeys(warnings)),
        missing_evidence=missing,
        recommendations=list(dict.fromkeys(recommendations)),
        approvals=approval_list,
    )
