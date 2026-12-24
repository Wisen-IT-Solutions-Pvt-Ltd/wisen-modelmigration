"""Report content model shared by the Markdown and HTML renderers.

Every number comes from the evaluation report; nothing is filled in. Missing values are shown
as ``n/a`` together with the reason when one is known.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..models.policies import ReadinessAssessment
from ..models.results import EvaluationReport, EvaluationStatus
from .text import ms, pct


@dataclass
class Block:
    kind: str  # "p" | "ul" | "table" | "kv" | "status"
    text: str = ""
    items: list[str] = field(default_factory=list)
    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)


@dataclass
class Section:
    title: str
    blocks: list[Block] = field(default_factory=list)


def _n(value: Any) -> str:
    return "n/a" if value is None else str(value)


def build_document(report: EvaluationReport, assessment: ReadinessAssessment | None = None) -> list[Section]:
    s, t, c, p = report.source_summary, report.target_summary, report.comparison, report.provenance
    sections: list[Section] = []

    sections.append(
        Section(
            "Migration",
            [
                Block(
                    "table",
                    headers=["", "Value"],
                    rows=[
                        ["Migration", report.migration_name],
                        ["Source", f"{report.source} ({p.source_request.get('api_family')})"],
                        ["Target", f"{report.target} ({p.target_request.get('api_family')})"],
                        ["Mode", report.mode],
                        ["Run", report.run_id],
                        ["Run status", report.status + (f" - {report.stop_reason}" if report.stop_reason else "")],
                        ["Report digest", _n(report.digest)],
                    ],
                )
            ],
        )
    )
    sections.append(
        Section(
            "Evaluation dataset",
            [
                Block(
                    "table",
                    headers=["", "Value"],
                    rows=[
                        ["Dataset", f"{p.dataset_name} version {p.dataset_version}"],
                        ["Fingerprint", p.dataset_fingerprint],
                        ["Cases", str(p.case_count)],
                        ["Repetitions", str(p.repetitions)],
                        ["Paired results", f"{c.paired_cases} ({c.incomplete_pairs} without a verdict on both sides)"],
                    ],
                )
            ],
        )
    )

    compat_blocks: list[Block] = []
    if report.compatibility is None:
        compat_blocks.append(Block("p", text="Compatibility analysis was not run."))
    else:
        cr = report.compatibility
        compat_blocks.append(Block("status", text=cr.status.value))
        if cr.issues:
            compat_blocks.append(
                Block(
                    "table",
                    headers=["Severity", "Code", "Finding", "Recommendation"],
                    rows=[[i.severity, i.code, i.finding, i.recommendation] for i in cr.issues if i.severity != "info"]
                    or [["-", "-", "Only informational findings.", "-"]],
                )
            )
        compat_blocks.append(Block("p", text=cr.disclaimer))
    sections.append(Section("Request compatibility", compat_blocks))

    def row(name: str, a: str, b: str) -> list[str]:
        return [name, a, b]

    def interval(x: Any) -> str:
        return f" (95% CI {pct(x.low)}-{pct(x.high)})" if x else ""

    sections.append(
        Section(
            "Overall test results",
            [
                Block(
                    "table",
                    headers=["Metric", "Source", "Target"],
                    rows=[
                        row(
                            "Pass rate",
                            pct(s.pass_rate) + interval(s.pass_rate_interval),
                            pct(t.pass_rate) + interval(t.pass_rate_interval),
                        ),
                        row("Passed / failed", f"{s.passed} / {s.failed}", f"{t.passed} / {t.failed}"),
                        row(
                            "Errors (provider / evaluator)",
                            f"{s.provider_errors} / {s.evaluator_errors}",
                            f"{t.provider_errors} / {t.evaluator_errors}",
                        ),
                        row(
                            "Skipped / inconclusive",
                            f"{s.skipped} / {s.inconclusive}",
                            f"{t.skipped} / {t.inconclusive}",
                        ),
                        row("Weighted pass rate", pct(s.weighted_pass_rate), pct(t.weighted_pass_rate)),
                    ],
                ),
                Block(
                    "p",
                    text=f"Paired verdicts: both pass {c.both_pass}, source only {c.source_only_pass}, "
                    f"target only {c.target_only_pass}, both fail {c.both_fail}. Pass-rate change: "
                    + (f"{c.pass_rate_change:+.1f} points." if c.pass_rate_change is not None else "n/a."),
                ),
            ],
        )
    )

    critical_rows = []
    for pair in report.results:
        if pair.classification == "source_only_pass" or (
            pair.target.critical and pair.target.status in (EvaluationStatus.FAIL, EvaluationStatus.ERROR)
        ):
            critical_rows.append(
                [
                    pair.case_id,
                    str(pair.repetition),
                    pair.priority,
                    f"{pair.source.status.value} -> {pair.target.status.value}",
                    ", ".join(pair.target.failed_evaluators)
                    or (pair.target.response.error.kind if pair.target.response.error else ""),
                ]
            )
    sections.append(
        Section(
            "Regressions and critical failures",
            [
                Block(
                    "table",
                    headers=["Case", "Rep", "Priority", "Source -> Target", "Failed checks"],
                    rows=critical_rows[:200],
                )
            ]
            if critical_rows
            else [
                Block("p", text="No case passed on the source and failed on the target, and no critical case failed.")
            ],
        )
    )

    sections.append(
        Section(
            "Structured output",
            [
                Block(
                    "table",
                    headers=["Metric", "Source", "Target"],
                    rows=[
                        row("Cases with a schema", str(s.schema_cases), str(t.schema_cases)),
                        row(
                            "Provider enforcement requested",
                            str(s.schema_requested_with_provider),
                            str(t.schema_requested_with_provider),
                        ),
                        row("Parsed as JSON", str(s.schema_parsed), str(t.schema_parsed)),
                        row("Valid against schema", str(s.schema_valid), str(t.schema_valid)),
                        row("Conformance rate", pct(s.schema_pass_rate), pct(t.schema_pass_rate)),
                        row(
                            "Refusals / truncations",
                            f"{s.refusals} / {s.truncations}",
                            f"{t.refusals} / {t.truncations}",
                        ),
                        row(
                            "Most omitted fields",
                            ", ".join(list(s.field_omissions)[:5]) or "-",
                            ", ".join(list(t.field_omissions)[:5]) or "-",
                        ),
                    ],
                ),
                Block(
                    "p",
                    text="Requesting enforcement, parsing, schema validity and business rules are counted separately.",
                ),
            ],
        )
    )
    sections.append(
        Section(
            "Tool use",
            [
                Block(
                    "table",
                    headers=["Metric", "Source", "Target"],
                    rows=[
                        row("Cases with tool expectations", str(s.tool_cases), str(t.tool_cases)),
                        row("Conformant", str(s.tool_conformant), str(t.tool_conformant)),
                        row("Conformance rate", pct(s.tool_pass_rate), pct(t.tool_pass_rate)),
                    ],
                ),
                Block("p", text="Tools were never executed; multi-step cases used deterministic fixtures."),
            ],
        )
    )
    sections.append(
        Section(
            "Token usage (provider-reported)",
            [
                Block(
                    "table",
                    headers=["Tokens", "Source", "Target"],
                    rows=[
                        row("Input (all)", str(s.usage.input_tokens), str(t.usage.input_tokens)),
                        row("  uncached", str(s.usage.uncached_input_tokens), str(t.usage.uncached_input_tokens)),
                        row("  cache read", str(s.usage.cache_read_tokens), str(t.usage.cache_read_tokens)),
                        row("  cache write", str(s.usage.cache_write_tokens), str(t.usage.cache_write_tokens)),
                        row("Output (all)", str(s.usage.output_tokens), str(t.usage.output_tokens)),
                        row("  reasoning", str(s.usage.reasoning_tokens), str(t.usage.reasoning_tokens)),
                        row(
                            "Responses without usage",
                            str(s.usage.responses_without_usage),
                            str(t.usage.responses_without_usage),
                        ),
                    ],
                ),
                Block(
                    "p",
                    text="Providers tokenize differently; token counts are not directly comparable across providers.",
                ),
            ],
        )
    )
    cost_blocks: list[Block] = []
    if c.cost is None:
        cost_blocks.append(Block("p", text="No pricing snapshot was configured, so cost was not estimated."))
    else:
        cc = c.cost
        cost_blocks.append(
            Block(
                "table",
                headers=["", "Source", "Target"],
                rows=[
                    row(
                        "Estimated cost",
                        f"{_n(cc.source_cost.amount)} {cc.currency}",
                        f"{_n(cc.target_cost.amount)} {cc.currency}",
                    ),
                    row("Complete", str(cc.source_cost.complete), str(cc.target_cost.complete)),
                    row(
                        "Cost per passed result",
                        f"{_n(cc.source_cost_per_success)}",
                        f"{_n(cc.target_cost_per_success)}",
                    ),
                    row(
                        "Unknown components",
                        "; ".join(cc.source_cost.unknown_components) or "-",
                        "; ".join(cc.target_cost.unknown_components) or "-",
                    ),
                ],
            )
        )
        cost_blocks.append(
            Block(
                "p",
                text=f"Difference: {_n(cc.difference)} {cc.currency}"
                + (f" ({cc.percent_difference:+.1f}%)" if cc.percent_difference is not None else "")
                + f". Pricing snapshot: {cc.snapshot}.",
            )
        )
        cost_blocks.append(Block("ul", items=cc.caveats))
    sections.append(Section("Cost comparison", cost_blocks))

    lat = c.latency
    sections.append(
        Section(
            "Latency",
            [
                Block(
                    "table",
                    headers=["Statistic", "Source", "Target"],
                    rows=[
                        row("Samples", str(s.latency.count), str(t.latency.count)),
                        row("Mean", ms(s.latency.mean_ms), ms(t.latency.mean_ms)),
                        row("Median", ms(s.latency.median_ms), ms(t.latency.median_ms)),
                        row("P90", ms(s.latency.p90_ms), ms(t.latency.p90_ms)),
                        row("P95", ms(s.latency.p95_ms), ms(t.latency.p95_ms)),
                        row(
                            "Min / max",
                            f"{ms(s.latency.min_ms)} / {ms(s.latency.max_ms)}",
                            f"{ms(t.latency.min_ms)} / {ms(t.latency.max_ms)}",
                        ),
                    ],
                ),
                Block(
                    "p",
                    text=(
                        f"Median change {lat.median_change_percent:+.1f}% over {lat.paired_samples} paired requests"
                        if lat and lat.median_change_percent is not None
                        else "No paired latency comparison available"
                    )
                    + (f" ({lat.note})" if lat and lat.note else "")
                    + f". Percentiles: {s.latency.percentile_method}. "
                    "Time to first token is not measured (requests are not streamed).",
                ),
            ],
        )
    )
    mc = c.mcnemar
    sections.append(
        Section(
            "Reliability and statistics",
            [
                Block(
                    "table",
                    headers=["Metric", "Source", "Target"],
                    rows=[
                        row("Provider error rate", pct(s.error_rate), pct(t.error_rate)),
                        row("Timeout rate", pct(s.timeout_rate), pct(t.timeout_rate)),
                        row("Retries", str(s.retries), str(t.retries)),
                        row(
                            "Error kinds",
                            ", ".join(f"{k}: {v}" for k, v in s.error_kinds.items()) or "-",
                            ", ".join(f"{k}: {v}" for k, v in t.error_kinds.items()) or "-",
                        ),
                        row("Per-case pass-rate variance", _n(s.pass_rate_variance), _n(t.pass_rate_variance)),
                    ],
                ),
                Block(
                    "p",
                    text=(
                        f"{mc.method}: p = {mc.p_value:.4g} over {mc.pairs} paired verdicts; "
                        + ("significant at alpha 0.05." if mc.significant else "not significant at alpha 0.05.")
                    )
                    if mc and mc.p_value is not None
                    else f"No significance test: {mc.note if mc else 'no paired verdicts'}.",
                ),
            ],
        )
    )

    if assessment is not None:
        blocks = [Block("status", text=assessment.status.value)]
        if assessment.blockers:
            blocks.append(Block("ul", items=[f"Blocker: {b}" for b in assessment.blockers]))
        if assessment.missing_evidence:
            blocks.append(Block("ul", items=[f"Missing evidence: {m}" for m in assessment.missing_evidence]))
        if assessment.warnings:
            blocks.append(Block("ul", items=[f"Warning: {w}" for w in assessment.warnings]))
        blocks.append(
            Block(
                "table",
                headers=["Criterion", "Status", "Detail"],
                rows=[[cr.name, cr.status, cr.message] for cr in assessment.criteria if cr.status != "not_configured"],
            )
        )
        blocks.append(
            Block("p", text=f"Policy {assessment.policy_name} v{assessment.policy_version}. {assessment.disclaimer}")
        )
        sections.append(Section("Migration readiness", blocks))
    else:
        sections.append(
            Section("Migration readiness", [Block("p", text="Not assessed. Run 'wisen-migrate assess' with a policy.")])
        )

    limitations = [
        "Results cover the tested cases under the recorded conditions only; model outputs are not deterministic.",
        "Different models are not expected to produce identical answers; assertions define what counts as acceptable.",
        "Costs are estimates from reported usage and the configured pricing snapshot, not invoices.",
        "Latency depends on time of day, region, load and rate limits; compare paired samples, not single requests.",
        "Provider-side schema enforcement is reported separately from application-side validation.",
    ]
    sections.append(Section("Uncertainty and limitations", [Block("ul", items=limitations + report.warnings)]))
    sections.append(
        Section(
            "Configuration versions",
            [
                Block(
                    "table",
                    headers=["Item", "Version"],
                    rows=[
                        ["Configuration", f"v{p.config_version} {p.config_fingerprint}"],
                        ["Dataset", f"v{p.dataset_version} {p.dataset_fingerprint}"],
                        ["Prompt adaptation", _n(p.prompt_adaptation)],
                        ["Pricing snapshot", _n(p.pricing_snapshot)],
                        ["Evaluators", ", ".join(f"{k}@{v}" for k, v in p.evaluator_versions.items())],
                    ],
                )
            ],
        )
    )
    sections.append(
        Section(
            "Execution provenance",
            [
                Block(
                    "table",
                    headers=["Item", "Value"],
                    rows=[
                        ["Package", f"wisen-modelmigration {p.package_version}"],
                        ["Python", p.python_version],
                        ["SDKs", ", ".join(f"{k} {v or 'not installed'}" for k, v in p.sdk_versions.items())],
                        [
                            "Started / completed",
                            f"{p.started_at.isoformat()} / {p.completed_at.isoformat() if p.completed_at else 'n/a'}",
                        ],
                        ["Execution order", f"{p.execution_order} (seed {_n(p.seed)})"],
                        ["Retry policy", ", ".join(f"{k}={v}" for k, v in p.retry_policy.items())],
                        ["Concurrency", ", ".join(f"{k}={v}" for k, v in p.concurrency.items())],
                        ["Recordings", _n(p.recordings_fingerprint)],
                        ["Content capture", p.content_capture],
                        ["Limits", ", ".join(f"{k}={v}" for k, v in report.limits.items() if v is not None) or "-"],
                    ],
                )
            ],
        )
    )
    steps = []
    if assessment is not None:
        steps += assessment.recommendations
    if report.compatibility is not None:
        steps += report.compatibility.recommendations[:5]
    if not steps:
        steps = [
            "Assess the run against a readiness policy.",
            "Repeat the evaluation with more cases or repetitions if results are inconclusive.",
        ]
    sections.append(Section("Suggested next steps", [Block("ul", items=list(dict.fromkeys(steps)))]))
    return sections
