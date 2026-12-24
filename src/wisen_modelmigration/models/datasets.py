"""Test datasets: cases, expectations, assertions and deterministic tool fixtures."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .._util import fingerprint

CASE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$"
Priority = Literal["critical", "high", "medium", "low"]


class ConversationTurn(BaseModel):
    """One scripted turn of a multi-turn test case.

    ``user`` and ``assistant`` turns carry ``content``. ``tool_call`` and ``tool_result``
    turns replay earlier tool use: they are rendered as OpenAI ``function_call`` /
    ``function_call_output`` items or Anthropic ``tool_use`` / ``tool_result`` blocks. All
    scripted turns are *replayed history*; only the final model turn is generated.
    """

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant", "tool_call", "tool_result"]
    content: str | None = None
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    call_id: str | None = None
    result: Any = None
    is_error: bool = False

    @model_validator(mode="after")
    def _shape(self) -> ConversationTurn:
        if self.role in ("user", "assistant") and self.content is None:
            raise ValueError(f"{self.role} turns need content")
        if self.role == "tool_call" and (not self.tool_name or not self.call_id):
            raise ValueError("tool_call turns need tool_name and call_id")
        if self.role == "tool_result" and not self.call_id:
            raise ValueError("tool_result turns need call_id")
        return self


class ExpectedToolCall(BaseModel):
    """A tool call the case expects. ``arguments`` is a subset match on argument values."""

    model_config = ConfigDict(extra="forbid")

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    required_arguments: list[str] = Field(default_factory=list)
    argument_schema: dict[str, Any] | None = None
    position: int | None = Field(default=None, ge=0)


class ToolFixture(BaseModel):
    """A deterministic, mocked tool result. Real tools are never executed by the runner."""

    model_config = ConfigDict(extra="forbid")

    tool: str
    arguments: dict[str, Any] | None = None  # None matches any arguments
    result: Any = None
    is_error: bool = False

    def matches(self, name: str, arguments: dict[str, Any] | None) -> bool:
        if name != self.tool:
            return False
        if self.arguments is None:
            return True
        args = arguments or {}
        return all(args.get(k) == v for k, v in self.arguments.items())


_ASSERTION_FIELDS = {"type", "id", "critical", "description", "weight"}


class AssertionSpec(BaseModel):
    """A declarative assertion. Extra keys become ``params``::

    {"type": "regex", "pattern": "^ORD-[0-9]+$", "critical": true}
    """

    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=64)
    id: str | None = Field(default=None, max_length=128)
    critical: bool = False
    weight: float = Field(default=1.0, ge=0)
    description: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _collect_params(cls, data: Any) -> Any:
        if isinstance(data, dict) and "params" not in data:
            params = {k: v for k, v in data.items() if k not in _ASSERTION_FIELDS}
            base = {k: v for k, v in data.items() if k in _ASSERTION_FIELDS}
            return {**base, "params": params}
        return data


class TestCase(BaseModel):
    __test__ = False  # not a pytest class

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=CASE_ID_PATTERN)
    name: str | None = None
    input: str | list[ConversationTurn]
    context: str | None = None
    expected_output: str | None = None
    match: Literal["exact", "case_insensitive", "normalized"] = "exact"
    expected_keywords: list[str] = Field(default_factory=list)
    expected_schema: dict[str, Any] | None = None
    expected_tool_calls: list[ExpectedToolCall] = Field(default_factory=list)
    expect_no_tool_calls: bool = False
    tool_fixtures: list[ToolFixture] = Field(default_factory=list)
    assertions: list[AssertionSpec] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    priority: Priority = "medium"
    weight: float = Field(default=1.0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _shape(self) -> TestCase:
        if isinstance(self.input, list):
            if not self.input:
                raise ValueError("conversation input must not be empty")
            if self.input[-1].role not in ("user", "tool_result"):
                raise ValueError("a conversation must end with a user or tool_result turn")
        elif not self.input.strip():
            raise ValueError("input must not be empty")
        if self.expected_tool_calls and self.expect_no_tool_calls:
            raise ValueError("expected_tool_calls and expect_no_tool_calls are mutually exclusive")
        return self

    @property
    def critical(self) -> bool:
        return self.priority == "critical" or any(a.critical for a in self.assertions)

    @property
    def is_conversation(self) -> bool:
        return isinstance(self.input, list)


class MigrationDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    version: str = "1"
    description: str | None = None
    cases: list[TestCase]
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_ids(self) -> MigrationDataset:
        seen: set[str] = set()
        duplicates = sorted({c.id for c in self.cases if c.id in seen or seen.add(c.id)})  # type: ignore[func-returns-value]
        if duplicates:
            raise ValueError(f"duplicate test case ids: {', '.join(duplicates[:10])}")
        return self

    def fingerprint(self) -> str:
        return fingerprint(
            {"name": self.name, "version": self.version, "cases": [c.model_dump(mode="json") for c in self.cases]}
        )

    def case(self, case_id: str) -> TestCase:
        for c in self.cases:
            if c.id == case_id:
                return c
        raise KeyError(case_id)

    def filter(self, *, tags: list[str] | None = None, ids: list[str] | None = None) -> MigrationDataset:
        cases = self.cases
        if tags:
            wanted = set(tags)
            cases = [c for c in cases if wanted & set(c.tags)]
        if ids:
            wanted_ids = set(ids)
            cases = [c for c in cases if c.id in wanted_ids]
        return self.model_copy(update={"cases": cases})
