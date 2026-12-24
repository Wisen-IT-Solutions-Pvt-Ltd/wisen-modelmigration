"""Markdown report."""

from __future__ import annotations

from ..models.policies import ReadinessAssessment
from ..models.results import EvaluationReport
from .document import build_document


def _cell(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("`", "\\`")
    return escaped.replace("<", "&lt;").replace(">", "&gt;")


def _line(text: str) -> str:
    # Neutralize HTML and markdown link syntax that could come from evaluator messages.
    return text.replace("<", "&lt;").replace(">", "&gt;").replace("\n", " ")


def render_markdown(report: EvaluationReport, assessment: ReadinessAssessment | None = None) -> str:
    out = [f"# wisen-modelmigration report: {_line(report.migration_name)}", ""]
    for index, section in enumerate(build_document(report, assessment), start=1):
        out += [f"## {index}. {section.title}", ""]
        for block in section.blocks:
            if block.kind == "p":
                out += [_line(block.text), ""]
            elif block.kind == "status":
                out += [f"**Status: {block.text}**", ""]
            elif block.kind == "ul":
                out += [f"- {_line(i)}" for i in block.items] + [""]
            elif block.kind == "table":
                out.append("| " + " | ".join(_cell(h) for h in block.headers) + " |")
                out.append("|" + "|".join("---" for _ in block.headers) + "|")
                out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in block.rows]
                out.append("")
    return "\n".join(out).rstrip() + "\n"
