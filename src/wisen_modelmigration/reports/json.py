"""JSON report (the canonical, machine-readable evidence)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models.policies import ReadinessAssessment
from ..models.results import EvaluationReport


def report_to_dict(report: EvaluationReport, assessment: ReadinessAssessment | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"report": report.model_dump(mode="json")}
    if assessment is not None:
        data["assessment"] = assessment.model_dump(mode="json")
    return data


def render_json(report: EvaluationReport, assessment: ReadinessAssessment | None = None, *, indent: int = 2) -> str:
    return json.dumps(report_to_dict(report, assessment), indent=indent, ensure_ascii=False)


def load_report(path: str | Path) -> tuple[EvaluationReport, ReadinessAssessment | None]:
    """Load a report written by :func:`render_json` (or a bare report object)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "report" in data:
        assessment = ReadinessAssessment.model_validate(data["assessment"]) if data.get("assessment") else None
        return EvaluationReport.model_validate(data["report"]), assessment
    return EvaluationReport.model_validate(data), None
