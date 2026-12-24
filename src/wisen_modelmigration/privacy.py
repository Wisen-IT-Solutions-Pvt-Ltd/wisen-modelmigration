"""Content capture policies and redaction.

Capture levels for stored and exported evidence:

* ``full`` - model text, structured values and tool arguments are kept.
* ``redacted`` (local default) - text is kept with secrets, e-mail addresses, phone numbers and
  card numbers masked.
* ``metadata_only`` (server default) - no model text, structured values or tool arguments;
  verdicts, statuses, usage, latency and evaluator reasons remain.

Evaluation always runs on the unredacted response in memory; capture applies to what is
stored or exported afterwards. Pattern-based redaction cannot guarantee that every sensitive
value is removed.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from .models.responses import NormalizedResponse

CaptureLevel = Literal["full", "redacted", "metadata_only"]
CAPTURE_LEVELS: tuple[str, ...] = ("full", "redacted", "metadata_only")

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:wmm|wms)_[A-Za-z0-9_\-]{16,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[REDACTED_NUMBER]"),
    (re.compile(r"\+?\d{1,3}[ .\-]?\(?\d{2,4}\)?[ .\-]?\d{3,4}[ .\-]?\d{3,4}\b"), "[REDACTED_PHONE]"),
]
_SECRET_ONLY = _PATTERNS[:4]


def redact_text(text: str, *, secrets_only: bool = False) -> str:
    for pattern, replacement in _SECRET_ONLY if secrets_only else _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_value(value: Any, *, secrets_only: bool = False, depth: int = 0) -> Any:
    if depth > 50:
        return "[REDACTED_DEEP_VALUE]"
    if isinstance(value, str):
        return redact_text(value, secrets_only=secrets_only)
    if isinstance(value, dict):
        return {k: redact_value(v, secrets_only=secrets_only, depth=depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v, secrets_only=secrets_only, depth=depth + 1) for v in value]
    return value


def apply_capture(response: NormalizedResponse, level: CaptureLevel) -> NormalizedResponse:
    if level == "full":
        return response
    if level == "redacted":
        return response.model_copy(
            update={
                "text": redact_text(response.text) if response.text else response.text,
                "structured": redact_value(response.structured),
                "refusal": redact_text(response.refusal) if response.refusal else response.refusal,
                "tool_calls": [
                    c.model_copy(
                        update={
                            "arguments": redact_value(c.arguments),
                            "raw_arguments": redact_text(c.raw_arguments) if c.raw_arguments else None,
                            "fixture_result": redact_value(c.fixture_result),
                        }
                    )
                    for c in response.tool_calls
                ],
                "content_redacted": True,
            }
        )
    return response.model_copy(
        update={
            "text": None,
            "structured": None,
            "refusal": "[refusal]" if response.refusal else None,
            "tool_calls": [
                c.model_copy(update={"arguments": None, "raw_arguments": None, "fixture_result": None})
                for c in response.tool_calls
            ],
            "usage": response.usage.model_copy(update={"raw": {}}) if response.usage else None,
            "content_redacted": True,
        }
    )


def scrub_observed(value: Any, level: CaptureLevel) -> Any:
    """Evaluator 'observed' values can contain output fragments."""
    if level == "full":
        return value
    if level == "redacted":
        return redact_value(value)
    if isinstance(value, int | float | bool) or value is None:
        return value
    return "[omitted]"
