"""Plain-text summary (``report.summary``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..models.policies import ReadinessAssessment
    from ..models.results import EvaluationReport


def pct(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value * 100:.{digits}f}%"


def ms(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value / 1000:.2f}s" if value >= 1000 else f"{value:.0f} ms"


def render_summary(report: EvaluationReport, assessment: ReadinessAssessment | None = None) -> str:
    s, t, c = report.source_summary, report.target_summary, report.comparison
    lines = [
        "wisen-modelmigration report",
        "",
        f"Migration: {report.migration_name} ({report.source} -> {report.target})",
        f"Mode: {report.mode}   Run: {report.run_id}   Status: {report.status}"
        + (f" ({report.stop_reason})" if report.stop_reason else ""),
        f"Dataset: {report.provenance.dataset_name}@{report.provenance.dataset_version} "
        f"({report.provenance.case_count} cases x {report.provenance.repetitions} repetition(s))",
        f"Paired results: {c.paired_cases} ({c.paired_cases - c.incomplete_pairs} with verdicts on both sides)",
        "",
        f"Pass rate:          source {pct(s.pass_rate)} ({s.passed}/{s.passed + s.failed})   "
        f"target {pct(t.pass_rate)} ({t.passed}/{t.passed + t.failed})",
    ]
    if s.schema_cases or t.schema_cases:
        lines.append(
            f"Structured output:  source {pct(s.schema_pass_rate)} (n={s.schema_cases})   "
            f"target {pct(t.schema_pass_rate)} (n={t.schema_cases})"
        )
    if s.tool_cases or t.tool_cases:
        lines.append(
            f"Tool conformance:   source {pct(s.tool_pass_rate)} (n={s.tool_cases})   "
            f"target {pct(t.tool_pass_rate)} (n={t.tool_cases})"
        )
    lines.append(
        f"Provider errors:    source {s.provider_errors}   target {t.provider_errors}   "
        f"(skipped: {s.skipped} / {t.skipped})"
    )
    lines.append(
        f"Median latency:     source {ms(s.latency.median_ms)}   target {ms(t.latency.median_ms)}   "
        f"(n={s.latency.count}/{t.latency.count})"
    )
    if c.cost is not None:
        if c.cost.complete and c.cost.percent_difference is not None:
            lines.append(
                f"Estimated cost:     source {c.cost.source_cost.amount} {c.cost.currency}   target "
                f"{c.cost.target_cost.amount} {c.cost.currency}   ({c.cost.percent_difference:+.1f}%)"
            )
        else:
            lines.append(
                "Estimated cost:     incomplete ("
                + "; ".join((c.cost.source_cost.unknown_components + c.cost.target_cost.unknown_components)[:2])
                + ")"
            )
    if c.regressed_cases:
        lines.append(f"Regressed cases ({len(c.regressed_cases)}): " + ", ".join(c.regressed_cases[:10]))
    if report.compatibility is not None:
        lines.append(
            f"Compatibility: {report.compatibility.status.value} ({len(report.compatibility.issues)} finding(s))"
        )
    if assessment is not None:
        lines += ["", f"Readiness: {assessment.status.value}"]
        for b in assessment.blockers:
            lines.append(f"  blocker: {b}")
        for m in assessment.missing_evidence:
            lines.append(f"  missing evidence: {m}")
        for w in assessment.warnings:
            lines.append(f"  warning: {w}")
    if report.warnings:
        lines.append("")
        lines += [f"Note: {w}" for w in report.warnings[:10]]
    return "\n".join(lines)
