"""Readiness assessment, regression detection and report rendering."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any

import pytest
from helpers import an_text, config, dataset, oa_text, rec, recordings

from wisen_modelmigration import (
    Approval,
    MigrationPolicy,
    MigrationRunner,
    ModelTarget,
    ReadinessStatus,
    assess_migration,
    compare_runs,
)
from wisen_modelmigration.exceptions import UnsupportedComparisonError
from wisen_modelmigration.reports import (
    github_annotations,
    github_summary,
    load_report,
    render,
    render_html,
    render_junit,
    render_markdown,
)
from wisen_modelmigration.reports.ci import _escape_data

CASES = [
    {"id": "c1", "input": "x", "expected_output": "billing", "match": "case_insensitive"},
    {"id": "c2", "input": "x", "expected_output": "shipping", "match": "case_insensitive", "priority": "critical"},
]


def run(
    target_texts: dict[str, str],
    *,
    cfg: Any = None,
    cases: list[dict[str, Any]] | None = None,
    errors: dict[str, dict[str, Any]] | None = None,
) -> Any:
    cases = cases or CASES
    entries = []
    for c in cases:
        expected = c.get("expected_output", "ok")
        entries.append(rec(c["id"], "source", oa_text(expected, inp=1000, out=100), latency=100))
        if errors and c["id"] in errors:
            entries.append(rec(c["id"], "target", error=errors[c["id"]]))
        else:
            entries.append(
                rec(c["id"], "target", an_text(target_texts.get(c["id"], expected), inp=1000, out=100), latency=130)
            )
    return MigrationRunner(cfg or config(), dataset(*cases), recordings=recordings(entries)).run("offline")


def test_ready_with_warnings_when_only_soft_issues() -> None:
    report = run({})
    a = assess_migration(report, MigrationPolicy(minimum_pass_rate=0.9))
    assert a.status == ReadinessStatus.READY_WITH_WARNINGS  # weak statistics are reported as warnings
    assert any("statistically" in w or "Compatibility" in w for w in report.warnings + a.warnings)
    assert a.report_digest == report.digest and "does not" in a.disclaimer


def test_ready_without_warnings() -> None:
    cfg = config(
        target=ModelTarget(provider="openai", model="src-model"),
        request_policy=config().request_policy.model_copy(update={"instructions": None}),
    )
    cases = [{"id": f"c{i}", "input": "x", "expected_output": "ok"} for i in range(12)]
    entries = []
    for c in cases:
        entries += [
            rec(c["id"], "source", oa_text("ok"), latency=100),
            rec(c["id"], "target", oa_text("ok") | {}, latency=100) | {"provider": "openai"},
        ]
    report = MigrationRunner(cfg, dataset(*cases), recordings=recordings(entries), min_latency_samples=5).run("offline")
    a = assess_migration(report, MigrationPolicy(minimum_pass_rate=1.0))
    assert report.compatibility is not None
    assert a.status == ReadinessStatus.READY, (a.warnings, report.warnings)


def test_blocked_by_critical_failure_and_thresholds() -> None:
    report = run({"c2": "billing"})
    a = assess_migration(report, {"minimum_pass_rate": 0.9, "maximum_pass_rate_drop": 10})
    assert a.status == ReadinessStatus.BLOCKED
    names = {c.name for c in a.criteria if c.status == "not_met"}
    assert {"critical_tests", "minimum_pass_rate", "maximum_pass_rate_drop"} <= names
    assert any("c2" in b for b in a.blockers)


def test_inconclusive_when_run_incomplete_or_evidence_missing() -> None:
    report = run({}, errors={"c1": {"kind": "server"}})
    assert report.status == "completed"  # a provider error is a result, not missing data
    a = assess_migration(report, MigrationPolicy(maximum_error_rate=0.6))
    assert a.status in (ReadinessStatus.READY_WITH_WARNINGS, ReadinessStatus.READY)
    incomplete = MigrationRunner(
        config(), dataset(*CASES), recordings=recordings([rec("c1", "source", oa_text("billing"))])
    ).run("offline")
    b = assess_migration(incomplete, MigrationPolicy())
    assert b.status == ReadinessStatus.INCONCLUSIVE and b.missing_evidence
    c = assess_migration(run({}), MigrationPolicy(minimum_schema_pass_rate=0.9, maximum_cost_increase_percent=10))
    assert c.status == ReadinessStatus.BLOCKED or c.status == ReadinessStatus.INCONCLUSIVE
    assert any(m for m in c.missing_evidence if "schema" in m)


def test_cost_and_latency_criteria() -> None:
    report = run({})
    a = assess_migration(
        report, MigrationPolicy(maximum_cost_increase_percent=10, maximum_latency_regression_percent=50)
    )
    cost = next(c for c in a.criteria if c.name == "maximum_cost_increase")
    assert cost.status == "not_met" and cost.observed == pytest.approx(60.71, rel=1e-3)
    latency = next(c for c in a.criteria if c.name == "maximum_latency_regression")
    assert latency.status == "met" and latency.observed == pytest.approx(30.0)
    strict = assess_migration(
        report, MigrationPolicy(maximum_latency_regression_percent=50, inconclusive_latency="missing_evidence")
    )
    assert strict.status == ReadinessStatus.INCONCLUSIVE


def test_cost_criterion_without_pricing_is_missing_evidence() -> None:
    report = run({}, cfg=config(pricing_snapshot=None))
    a = assess_migration(report, MigrationPolicy(maximum_cost_increase_percent=10))
    assert a.status == ReadinessStatus.INCONCLUSIVE and "no pricing snapshot" in a.missing_evidence[0]


def test_incompatible_configuration_blocks() -> None:
    cfg = config(source=ModelTarget(provider="openai", model="src-model", request_parameters={"prompt": {"id": "p"}}))
    a = assess_migration(run({}, cfg=cfg), MigrationPolicy())
    assert a.status == ReadinessStatus.BLOCKED and any("incompatible" in b for b in a.blockers)
    relaxed = assess_migration(run({}, cfg=cfg), MigrationPolicy(block_on_incompatible=False))
    assert relaxed.status != ReadinessStatus.BLOCKED


def test_human_approval_must_match_digest() -> None:
    report = run({})
    policy = MigrationPolicy(require_human_approval=True)
    assert assess_migration(report, policy).status == ReadinessStatus.BLOCKED
    wrong = Approval(approved_by="lead", approved_at=datetime.now(UTC), report_digest="sha256:other")
    assert assess_migration(report, policy, approvals=[wrong]).status == ReadinessStatus.BLOCKED
    right = Approval(approved_by="lead", approved_at=datetime.now(UTC), report_digest=report.digest)
    approved = assess_migration(report, policy, approvals=[right])
    assert approved.status != ReadinessStatus.BLOCKED and approved.approvals[0].approved_by == "lead"


def test_judge_criterion_is_labelled_subjective() -> None:
    from wisen_modelmigration.evaluation.judges import JudgeReport, JudgeSideSummary

    jr = JudgeReport(
        run_id="r",
        judges=["j"],
        summaries=[JudgeSideSummary(judge_id="j", side="target", scored=2, errors=0, mean_score=4.5, pass_rate=0.5)],
        disclosures=["subjective"],
    )
    a = assess_migration(run({}), MigrationPolicy(minimum_judge_pass_rate=0.8), judge_report=jr)
    assert a.status == ReadinessStatus.BLOCKED
    assert any("subjective" in w for w in a.warnings)


# ------------------------------------------------------------------------------ regression


def test_compare_runs_detects_regressions_and_improvements() -> None:
    baseline = run({"c1": "nope"})
    candidate = run({"c2": "nope"})
    result = compare_runs(baseline, candidate)
    assert [r.case_id for r in result.regressions] == ["c2"] and result.regressions[0].critical
    assert [r.case_id for r in result.improvements] == ["c1"]
    assert {m.metric for m in result.metrics} >= {"pass_rate", "median_latency_ms", "cost_per_result"}
    latency = next(m for m in result.metrics if m.metric == "median_latency_ms")
    assert latency.classification == "inconclusive"  # too few samples
    assert "cause" in result.disclaimer


def test_compare_runs_error_pattern_and_dataset_guard() -> None:
    baseline = run({})
    candidate = run({}, errors={"c1": {"kind": "timeout"}})
    result = compare_runs(baseline, candidate)
    assert any(r.kind == "error_pattern" for r in result.regressions + result.inconclusive) or any(
        i.case_id == "c1" for i in result.inconclusive
    )
    other = run({}, cases=[{"id": "z1", "input": "x", "expected_output": "a"}])
    with pytest.raises(UnsupportedComparisonError):
        compare_runs(baseline, other)
    mapped = compare_runs(baseline, other, case_mapping={"z1": "c1"})
    assert mapped.compared_cases == 1 and mapped.dataset_changed
    loose = compare_runs(baseline, other, allow_dataset_change=True)
    assert loose.compared_cases == 0 and loose.only_in_candidate == ["z1"]


# --------------------------------------------------------------------------------- reports


def test_markdown_and_html_reports_have_all_sections() -> None:
    report = run({"c2": "billing"})
    a = assess_migration(report, MigrationPolicy(minimum_pass_rate=0.9))
    md = render_markdown(report, a)
    for title in [
        "Migration",
        "Request compatibility",
        "Overall test results",
        "Regressions and critical failures",
        "Structured output",
        "Tool use",
        "Token usage",
        "Cost comparison",
        "Latency",
        "Reliability and statistics",
        "Migration readiness",
        "Uncertainty and limitations",
        "Configuration versions",
        "Execution provenance",
        "Suggested next steps",
    ]:
        assert title in md, title
    assert "BLOCKED" in md
    html = render_html(report, a)
    assert html.startswith("<!DOCTYPE html>") and "Content-Security-Policy" in html and "<script" not in html


def test_html_and_markdown_escape_model_controlled_text() -> None:
    cases = [{"id": "c1", "input": "x", "expected_output": "<script>alert(1)</script>"}]
    report = run(
        {"c1": "<img src=x onerror=alert(1)>"}, cases=cases, cfg=config().model_copy(update={"name": "<b>evil</b>"})
    )
    html = render_html(report)
    assert "<script>alert(1)</script>" not in html and "<img" not in html and "<b>evil</b>" not in html
    md = render_markdown(report)
    assert "<b>evil</b>" not in md


def test_junit_and_github_outputs() -> None:
    report = run({"c2": "billing"})
    a = assess_migration(report, MigrationPolicy())
    root = ET.fromstring(render_junit(report, a))
    suite = root.find("testsuite")
    assert suite is not None and suite.get("tests") == "3" and suite.get("failures") == "2"
    lines = github_annotations(report, a)
    assert any(line.startswith("::error") for line in lines)
    assert "Migration" in github_summary(report, a)
    assert _escape_data("50%\nnext") == "50%25%0Anext"


def test_json_round_trip(tmp_path: Any) -> None:
    report = run({})
    a = assess_migration(report, MigrationPolicy())
    path = tmp_path / "r.json"
    path.write_text(render(report, "json", a), encoding="utf-8")
    loaded, loaded_a = load_report(path)
    assert loaded.digest == report.digest and loaded_a is not None and loaded_a.status == a.status
    bare = tmp_path / "bare.json"
    bare.write_text(report.model_dump_json(), encoding="utf-8")
    assert load_report(bare)[1] is None
    assert json.loads(render(report, "json"))["report"]["run_id"] == report.run_id
    with pytest.raises(ValueError):
        render(report, "pdf")
    assert "Pass rate" in render(report, "text")
