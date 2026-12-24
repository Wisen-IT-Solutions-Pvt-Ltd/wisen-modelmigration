"""Self-contained HTML report. Every value is HTML-escaped; no scripts, no external resources."""

from __future__ import annotations

from html import escape

from ..models.policies import ReadinessAssessment
from ..models.results import EvaluationReport
from .document import build_document

_STATUS_CLASS = {
    "READY": "ok",
    "COMPATIBLE": "ok",
    "READY_WITH_WARNINGS": "warn",
    "REQUIRES_ADAPTATION": "warn",
    "UNKNOWN": "warn",
    "INCONCLUSIVE": "warn",
    "BLOCKED": "bad",
    "INCOMPATIBLE": "bad",
}

_CSS = """
:root{--fg:#1d2433;--muted:#5b6475;--line:#d9dee7;--bg:#fff;--ok:#1f7a4d;--warn:#9a6700;--bad:#b42318}
@media (prefers-color-scheme:dark){:root{--fg:#e6e9ef;--muted:#a3abba;--line:#343b48;--bg:#14171d}}
body{font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--fg);background:var(--bg);margin:0}
main{max-width:1040px;margin:0 auto;padding:32px 24px 64px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 8px;padding-top:8px;border-top:1px solid var(--line)}
table{border-collapse:collapse;width:100%;margin:8px 0;font-size:14px}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
th{color:var(--muted);font-weight:600}
.status{display:inline-block;font-weight:700;padding:4px 10px;border-radius:6px;border:1px solid currentColor}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.muted{color:var(--muted)}
"""


def render_html(report: EvaluationReport, assessment: ReadinessAssessment | None = None) -> str:
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">",
        f"<title>{escape(report.migration_name)} - migration report</title>",
        f"<style>{_CSS}</style></head><body><main>",
        f"<h1>{escape(report.migration_name)}</h1>",
        f'<p class="muted">{escape(report.source)} &rarr; {escape(report.target)} &middot; {escape(report.mode)} run '
        f"{escape(report.run_id)}</p>",
    ]
    for index, section in enumerate(build_document(report, assessment), start=1):
        parts.append(f"<section><h2>{index}. {escape(section.title)}</h2>")
        for block in section.blocks:
            if block.kind == "p":
                parts.append(f"<p>{escape(block.text)}</p>")
            elif block.kind == "status":
                cls = _STATUS_CLASS.get(block.text, "")
                parts.append(f'<p><span class="status {cls}">{escape(block.text)}</span></p>')
            elif block.kind == "ul":
                parts.append("<ul>" + "".join(f"<li>{escape(i)}</li>" for i in block.items) + "</ul>")
            elif block.kind == "table":
                head = "".join(f"<th>{escape(h)}</th>" for h in block.headers)
                body = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in block.rows)
                parts.append(f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")
        parts.append("</section>")
    parts.append("</main></body></html>")
    return "\n".join(parts)
