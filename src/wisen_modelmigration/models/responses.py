"""Provider-neutral response records.

Only well-understood concepts are normalized. Everything provider-specific stays available in
``provider_metadata`` (and the raw usage object in ``UsageRecord.raw``). Hidden model reasoning
is never stored or reconstructed: reasoning appears only as a token count when the provider
reports one.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..exceptions import UsageError

Side = Literal["source", "target"]
Outcome = Literal[
    "completed",  # the model finished normally
    "truncated",  # hit the output-token limit or the context window
    "tool_handoff",  # stopped to call a tool and no fixture continued the conversation
    "refusal",  # the provider reported a refusal
    "incomplete",  # the provider reported an incomplete response for another reason
    "provider_error",  # the request failed (see ``error``)
    "unsupported_output",  # a response shape this package does not interpret
    "skipped",  # never sent (budget, cancellation, circuit breaker, ...)
]


class UsageRecord(BaseModel):
    """Provider-reported token usage with documented meanings. ``None`` means *not reported*.

    * ``input_tokens``: all input tokens processed, cached or not.
    * ``uncached_input_tokens``: input billed at the ordinary input rate.
    * ``cache_read_tokens`` / ``cache_write_tokens``: input read from / written to a prompt cache.
    * ``output_tokens``: all generated tokens, including reasoning tokens.
    * ``reasoning_tokens``: the part of ``output_tokens`` spent on internal reasoning.

    OpenAI reports cache reads and writes *inside* ``input_tokens``; Anthropic reports them *in
    addition to* ``input_tokens``. The adapters convert both to the meanings above.
    """

    model_config = ConfigDict(extra="forbid")

    provider: str
    input_tokens: int | None = None
    uncached_input_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None
    estimated: bool = False
    notes: list[str] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _non_negative(self) -> UsageRecord:
        for name in (
            "input_tokens",
            "uncached_input_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "output_tokens",
            "reasoning_tokens",
            "total_tokens",
        ):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise UsageError(f"{name} must not be negative")
        if (
            self.reasoning_tokens is not None
            and self.output_tokens is not None
            and self.reasoning_tokens > self.output_tokens
        ):
            raise UsageError("reasoning_tokens cannot exceed output_tokens")
        return self


class ToolCallRecord(BaseModel):
    """A tool call requested by a model, normalized across providers."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    tool_name: str
    arguments: dict[str, Any] | None = None
    raw_arguments: str | None = None  # the provider's serialized arguments, when given as text
    arguments_valid_json: bool = True
    call_id: str | None = None
    sequence_index: int = 0
    round_index: int = 0
    status: str | None = None
    schema_valid: bool | None = None
    schema_errors: list[str] = Field(default_factory=list)
    fixture_result: Any = None
    fixture_matched: bool | None = None


class ProviderErrorInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    message: str
    status_code: int | None = None
    retryable: bool = False
    request_id: str | None = None


class NormalizedResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    case_id: str
    side: Side
    repetition: int = 0
    request_id: str | None = None
    response_id: str | None = None
    outcome: Outcome
    status: str | None = None  # provider status / stop reason, verbatim
    finish_reason: str | None = None
    text: str | None = None
    structured: Any = None
    structured_parse_error: str | None = None
    refusal: str | None = None
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    tool_rounds: int = 0
    usage: UsageRecord | None = None
    latency_ms: float | None = None
    time_to_first_token_ms: float | None = None
    attempts: int = 1
    error: ProviderErrorInfo | None = None
    skip_reason: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    execution_index: int | None = None
    content_redacted: bool = False
    provider_metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def succeeded(self) -> bool:
        return self.outcome not in ("provider_error", "skipped")
