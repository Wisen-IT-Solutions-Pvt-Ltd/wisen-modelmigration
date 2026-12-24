"""Token usage normalization and aggregation.

Provider accounting rules applied (checked against the official SDK types, openai 3.x and
anthropic 2.x, and the providers' prompt-caching documentation):

**OpenAI Responses API** - ``usage.input_tokens`` is all input. ``input_tokens_details``
breaks it down: ``cached_tokens`` (billed cache reads) and ``cache_write_tokens`` (tokens
written to the cache) are *subsets* of ``input_tokens``; the remainder is ordinary input.
``output_tokens_details.reasoning_tokens`` is a subset of ``output_tokens``.

**Anthropic Messages API** - ``usage.input_tokens`` is uncached input only.
``cache_creation_input_tokens`` and ``cache_read_input_tokens`` are reported *in addition*;
all processed input is the sum of the three. ``output_tokens_details.thinking_tokens`` (when
present) is a subset of ``output_tokens``.

Missing fields stay ``None``. Negative counts are rejected.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..exceptions import UsageError
from ..models.responses import UsageRecord


def _int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise UsageError(f"{field} must be a number")
    if value < 0:
        raise UsageError(f"{field} must not be negative")
    if isinstance(value, float) and not value.is_integer():
        raise UsageError(f"{field} must be a whole number")
    return int(value)


def _get(mapping: Any, key: str) -> Any:
    if mapping is None:
        return None
    if isinstance(mapping, Mapping):
        return mapping.get(key)
    return getattr(mapping, key, None)


def normalize_openai_usage(raw: Mapping[str, Any] | None) -> UsageRecord | None:
    if raw is None:
        return None
    raw = dict(raw)
    notes: list[str] = []
    input_tokens = _int(raw.get("input_tokens"), "input_tokens")
    output_tokens = _int(raw.get("output_tokens"), "output_tokens")
    total = _int(raw.get("total_tokens"), "total_tokens")
    in_details = raw.get("input_tokens_details")
    out_details = raw.get("output_tokens_details")
    cache_read = _int(_get(in_details, "cached_tokens"), "cached_tokens")
    cache_write = _int(_get(in_details, "cache_write_tokens"), "cache_write_tokens")
    reasoning = _int(_get(out_details, "reasoning_tokens"), "reasoning_tokens")
    uncached: int | None = None
    if input_tokens is not None:
        uncached = input_tokens - (cache_read or 0) - (cache_write or 0)
        if uncached < 0:
            raise UsageError("cached and cache-write tokens exceed input_tokens")
        if cache_read is None:
            notes.append("cached_tokens not reported; uncached input assumes no cache reads")
        if cache_write is None and in_details is not None:
            notes.append("cache_write_tokens not reported")
    if total is None and input_tokens is not None and output_tokens is not None:
        total = input_tokens + output_tokens
    return UsageRecord(
        provider="openai",
        input_tokens=input_tokens,
        uncached_input_tokens=uncached,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning,
        total_tokens=total,
        notes=notes,
        raw=raw,
    )


def normalize_anthropic_usage(raw: Mapping[str, Any] | None) -> UsageRecord | None:
    if raw is None:
        return None
    raw = dict(raw)
    notes: list[str] = []
    uncached = _int(raw.get("input_tokens"), "input_tokens")
    cache_write = _int(raw.get("cache_creation_input_tokens"), "cache_creation_input_tokens")
    cache_read = _int(raw.get("cache_read_input_tokens"), "cache_read_input_tokens")
    output_tokens = _int(raw.get("output_tokens"), "output_tokens")
    reasoning = _int(_get(raw.get("output_tokens_details"), "thinking_tokens"), "thinking_tokens")
    total_input: int | None = None
    if uncached is not None:
        total_input = uncached + (cache_write or 0) + (cache_read or 0)
        if cache_write is None or cache_read is None:
            notes.append("cache token fields not reported; total input counts them as zero")
    total = total_input + output_tokens if total_input is not None and output_tokens is not None else None
    return UsageRecord(
        provider="anthropic",
        input_tokens=total_input,
        uncached_input_tokens=uncached,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning,
        total_tokens=total,
        notes=notes,
        raw=raw,
    )


_FIELDS = (
    "input_tokens",
    "uncached_input_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "output_tokens",
    "reasoning_tokens",
    "total_tokens",
)


class UsageTotals(BaseModel):
    """Sum of reported usage. ``missing`` counts responses that did not report a field."""

    model_config = ConfigDict(extra="forbid")

    responses: int = 0
    input_tokens: int = 0
    uncached_input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    missing: dict[str, int] = Field(default_factory=dict)
    responses_without_usage: int = 0

    @property
    def complete(self) -> bool:
        return self.responses_without_usage == 0 and not any(
            self.missing.get(f, 0) for f in ("input_tokens", "output_tokens")
        )


def sum_usage(records: Iterable[UsageRecord | None]) -> UsageTotals:
    totals = UsageTotals()
    for record in records:
        totals.responses += 1
        if record is None:
            totals.responses_without_usage += 1
            continue
        for name in _FIELDS:
            value = getattr(record, name)
            if value is None:
                totals.missing[name] = totals.missing.get(name, 0) + 1
            else:
                setattr(totals, name, getattr(totals, name) + value)
    return totals
