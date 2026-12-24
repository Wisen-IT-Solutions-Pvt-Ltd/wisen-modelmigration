"""CI outputs: JUnit XML and GitHub Actions annotations / step summary."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from ..models.policies import ReadinessAssessment, ReadinessStatus
from ..models.results import EvaluationReport, EvaluationStatus
from .text import pct

S = EvaluationStatus


def render_junit(
    report: EvaluationReport, assessment: ReadinessAssessment | None = None, *, side: str = "target"
) -> str:
    suites = ET.Element("testsuites", name=f"wisen-modelmigration {report.migration_name}")
    suite = ET.SubElement(suites, "testsuite", name=f"{side}: {report.target if side == 'target' else report.source}")
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for pair in report.results:
        result = pair.target if side == "target" else pair.source
        case = ET.SubElement(
            suite,
            "testcase",
            classname=f"{report.migration_name}.{side}",
            name=f"{pair.case_id}#{pair.repetition}",
            time=f"{(result.response.latency_ms or 0) / 1000:.3f}",
        )
        counts["tests"] += 1
        failed = [e for e in result.evaluations if e.status == S.FAIL]
        if result.status == S.FAIL:
            counts["failures"] += 1
            node = ET.SubElement(case, "failure", message=", ".join(e.evaluator_id for e in failed)[:500])
            node.text = "\n".join(f"{e.evaluator_id}: {e.reason or 'failed'}" for e in failed)[:4000]
        elif result.status == S.ERROR:
            counts["errors"] += 1
            reason = result.response.error.kind if result.response.error else (result.failure_domain or "error")
            ET.SubElement(case, "error", message=f"{result.failure_domain}: {reason}")
        elif result.status in (S.SKIPPED, S.INCONCLUSIVE):
            counts["skipped"] += 1
            ET.SubElement(case, "skipped", message=result.response.skip_reason or result.status.value)
    if assessment is not None:
        counts["tests"] += 1
        case = ET.SubElement(suite, "testcase", classname=f"{report.migration_name}.readiness", name="readiness")
        if assessment.status == ReadinessStatus.BLOCKED:
            counts["failures"] += 1
            node = ET.SubElement(case, "failure", message="BLOCKED")
            node.text = "\n".join(assessment.blockers)
        elif assessment.status == ReadinessStatus.INCONCLUSIVE:
            counts["errors"] += 1
            ET.SubElement(case, "error", message="INCONCLUSIVE: " + "; ".join(assessment.missing_evidence)[:400])
    for key, value in counts.items():
        suite.set(key, str(value))
    return ET.tostring(suites, encoding="unicode", xml_declaration=True)


def _escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


def github_annotations(report: EvaluationReport, assessment: ReadinessAssessment | None = None) -> list[str]:
    lines = []
    title = _escape_property(f"Migration {report.migration_name}")
    if assessment is not None:
        for blocker in assessment.blockers:
            lines.append(f"::error title={title}::{_escape_data(blocker)}")
        for missing in assessment.missing_evidence:
            lines.append(f"::warning title={title}::{_escape_data('Missing evidence: ' + missing)}")
        for warning in assessment.warnings:
            lines.append(f"::notice title={title}::{_escape_data(warning)}")
    for case_id in report.comparison.regressed_cases[:50]:
        lines.append(
            f"::warning title={title}::{_escape_data(f'Case {case_id} passes on the source but fails on the target')}"
        )
    return lines


def github_summary(report: EvaluationReport, assessment: ReadinessAssessment | None = None) -> str:
    s, t = report.source_summary, report.target_summary
    status = assessment.status.value if assessment else "not assessed"
    rows = [
        "| Metric | Source | Target |",
        "|---|---|---|",
        f"| Pass rate | {pct(s.pass_rate)} | {pct(t.pass_rate)} |",
        f"| Structured output | {pct(s.schema_pass_rate)} | {pct(t.schema_pass_rate)} |",
        f"| Tool conformance | {pct(s.tool_pass_rate)} | {pct(t.tool_pass_rate)} |",
        f"| Provider errors | {s.provider_errors} | {t.provider_errors} |",
    ]
    lines = [
        f"### Migration `{report.migration_name}`: **{status}**",
        "",
        f"`{report.source}` → `{report.target}` · {report.mode} · "
        f"{report.comparison.paired_cases} paired results · run `{report.run_id}`",
        "",
        *rows,
    ]
    if assessment and assessment.blockers:
        lines += ["", "**Blockers**", *[f"- {b}" for b in assessment.blockers]]
    return "\n".join(lines) + "\n"
