"""A compact, display-ready view of a source/target comparison (used by reports, CLI and API)."""

from __future__ import annotations

from typing import Any

from ..models.results import EvaluationReport, SideSummary


def _side(s: SideSummary) -> dict[str, Any]:
    return {
        "label": s.label,
        "results": s.results,
        "passed": s.passed,
        "failed": s.failed,
        "errored": s.errored,
        "skipped": s.skipped,
        "inconclusive": s.inconclusive,
        "pass_rate": s.pass_rate,
        "pass_rate_interval": s.pass_rate_interval.model_dump() if s.pass_rate_interval else None,
        "schema_pass_rate": s.schema_pass_rate,
        "schema_cases": s.schema_cases,
        "tool_pass_rate": s.tool_pass_rate,
        "tool_cases": s.tool_cases,
        "error_rate": s.error_rate,
        "timeout_rate": s.timeout_rate,
        "refusals": s.refusals,
        "truncations": s.truncations,
        "median_latency_ms": s.latency.median_ms,
        "p95_latency_ms": s.latency.p95_ms,
        "latency_samples": s.latency.count,
        "input_tokens": s.usage.input_tokens,
        "output_tokens": s.usage.output_tokens,
        "cost": str(s.cost.amount) if s.cost and s.cost.amount is not None else None,
        "cost_complete": s.cost.complete if s.cost else False,
        "critical_failures": s.critical_failures,
    }


def key_metrics(report: EvaluationReport) -> dict[str, Any]:
    c = report.comparison
    return {
        "run_id": report.run_id,
        "migration": report.migration_name,
        "mode": report.mode,
        "status": report.status,
        "source": _side(report.source_summary),
        "target": _side(report.target_summary),
        "paired_cases": c.paired_cases,
        "incomplete_pairs": c.incomplete_pairs,
        "pass_rate_change_points": c.pass_rate_change,
        "regressed_cases": c.regressed_cases,
        "improved_cases": c.improved_cases,
        "mcnemar_p_value": c.mcnemar.p_value if c.mcnemar else None,
        "significant": c.mcnemar.significant if c.mcnemar else False,
        "latency_median_change_percent": c.latency.median_change_percent if c.latency else None,
        "latency_conclusive": c.latency.conclusive if c.latency else False,
        "cost_difference": str(c.cost.difference) if c.cost and c.cost.difference is not None else None,
        "cost_percent_difference": c.cost.percent_difference if c.cost else None,
        "cost_complete": c.cost.complete if c.cost else False,
        "currency": c.cost.currency if c.cost else None,
        "compatibility": report.compatibility.status.value if report.compatibility else None,
    }
