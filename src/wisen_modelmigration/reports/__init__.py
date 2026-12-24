"""Report generators: JSON, Markdown, HTML, JUnit XML and GitHub Actions output."""

from .ci import github_annotations, github_summary, render_junit
from .html import render_html
from .json import load_report, render_json, report_to_dict
from .markdown import render_markdown
from .text import render_summary

FORMATS = ("json", "markdown", "html", "junit", "github")


def render(report, fmt: str, assessment=None) -> str:  # type: ignore[no-untyped-def]
    if fmt == "json":
        return render_json(report, assessment)
    if fmt in ("markdown", "md"):
        return render_markdown(report, assessment)
    if fmt == "html":
        return render_html(report, assessment)
    if fmt == "junit":
        return render_junit(report, assessment)
    if fmt == "github":
        return github_summary(report, assessment) + "\n".join(github_annotations(report, assessment))
    if fmt == "text":
        return render_summary(report, assessment)
    raise ValueError(f"unknown report format {fmt!r}")


__all__ = [
    "FORMATS",
    "github_annotations",
    "github_summary",
    "load_report",
    "render",
    "render_html",
    "render_json",
    "render_junit",
    "render_markdown",
    "render_summary",
    "report_to_dict",
]
