"""Tool-call evaluation and source/target tool-call comparison.

OpenAI ``function_call`` items and Anthropic ``tool_use`` blocks are both normalized into
:class:`~wisen_modelmigration.models.responses.ToolCallRecord` by the adapters, so the checks
here are provider-neutral.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field

from ..models.configuration import ToolDefinition
from ..models.datasets import ExpectedToolCall
from ..models.responses import ToolCallRecord

IssueKind = Literal[
    "missing_call",
    "unexpected_call",
    "wrong_tool",
    "missing_argument",
    "argument_mismatch",
    "invalid_arguments_json",
    "argument_schema_violation",
    "wrong_order",
    "wrong_count",
    "missing_call_id",
    "different_tool",
    "different_arguments",
    "different_count",
]


class ToolIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    side: Literal["source", "target", "both"]
    kind: IssueKind
    tool: str | None = None
    detail: str


class ToolCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conformant: bool
    issues: list[ToolIssue] = Field(default_factory=list)
    calls: int = 0
    parallel_calls_in_first_round: int = 0


class ToolCallComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: ToolCheck | None = None
    target: ToolCheck | None = None
    same_tools: bool
    same_arguments: bool
    issues: list[ToolIssue] = Field(default_factory=list)


def _schema_errors(arguments: dict[str, Any] | None, schema: dict[str, Any] | None) -> list[str]:
    if schema is None or arguments is None:
        return []
    validator = Draft202012Validator(schema)
    return [f"{'.'.join(map(str, e.absolute_path)) or '$'}: {e.message}" for e in validator.iter_errors(arguments)][:10]


def annotate_schema_validity(calls: Sequence[ToolCallRecord], tools: Sequence[ToolDefinition]) -> list[ToolCallRecord]:
    """Validate each call's arguments against its tool definition (sets ``schema_valid``)."""
    by_name = {t.name: t for t in tools}
    out = []
    for call in calls:
        definition = by_name.get(call.tool_name)
        if definition is None or not call.arguments_valid_json:
            out.append(call.model_copy(update={"schema_valid": False if not call.arguments_valid_json else None}))
            continue
        errors = _schema_errors(call.arguments, definition.parameters)
        out.append(call.model_copy(update={"schema_valid": not errors, "schema_errors": errors}))
    return out


def check_tool_calls(
    calls: Sequence[ToolCallRecord],
    expected: Sequence[ExpectedToolCall],
    *,
    side: Literal["source", "target"] = "target",
    ordered: bool = False,
    allow_extra: bool = False,
    tools: Sequence[ToolDefinition] = (),
) -> ToolCheck:
    """Check one side's tool calls against the expected calls."""
    issues: list[ToolIssue] = []
    remaining = list(calls)
    by_name = {t.name: t for t in tools}
    for call in calls:
        if not call.arguments_valid_json:
            issues.append(
                ToolIssue(
                    side=side,
                    kind="invalid_arguments_json",
                    tool=call.tool_name,
                    detail="arguments are not a JSON object",
                )
            )
        definition = by_name.get(call.tool_name)
        if definition is not None and call.arguments_valid_json:
            for err in _schema_errors(call.arguments, definition.parameters):
                issues.append(ToolIssue(side=side, kind="argument_schema_violation", tool=call.tool_name, detail=err))
    for index, exp in enumerate(expected):
        match_index = None
        for i, call in enumerate(remaining):
            if call.tool_name == exp.name:
                match_index = i
                break
        if match_index is None:
            issues.append(ToolIssue(side=side, kind="missing_call", tool=exp.name, detail="expected call was not made"))
            continue
        call = remaining.pop(match_index)
        args = call.arguments or {}
        for name in exp.required_arguments:
            if name not in args:
                issues.append(ToolIssue(side=side, kind="missing_argument", tool=exp.name, detail=name))
        for name, value in exp.arguments.items():
            if name not in args:
                issues.append(ToolIssue(side=side, kind="missing_argument", tool=exp.name, detail=name))
            elif args[name] != value:
                issues.append(
                    ToolIssue(
                        side=side,
                        kind="argument_mismatch",
                        tool=exp.name,
                        detail=f"{name}: expected {value!r}, got {args[name]!r}",
                    )
                )
        for err in _schema_errors(args, exp.argument_schema):
            issues.append(ToolIssue(side=side, kind="argument_schema_violation", tool=exp.name, detail=err))
        position = exp.position if exp.position is not None else (index if ordered else None)
        if position is not None:
            actual = calls.index(call)
            if actual != position:
                issues.append(
                    ToolIssue(
                        side=side,
                        kind="wrong_order",
                        tool=exp.name,
                        detail=f"expected position {position}, got {actual}",
                    )
                )
    if remaining and not allow_extra and expected:
        for call in remaining:
            issues.append(
                ToolIssue(side=side, kind="unexpected_call", tool=call.tool_name, detail="call was not expected")
            )
    first_round = sum(1 for c in calls if c.round_index == 0)
    return ToolCheck(conformant=not issues, issues=issues, calls=len(calls), parallel_calls_in_first_round=first_round)


def compare_tool_calls(
    source_calls: Sequence[ToolCallRecord],
    target_calls: Sequence[ToolCallRecord],
    expected_tools: Sequence[ExpectedToolCall | dict[str, Any]] | None = None,
    *,
    ordered: bool = False,
    allow_extra: bool = False,
    tools: Sequence[ToolDefinition] = (),
) -> ToolCallComparison:
    """Compare source and target tool decisions, and check both against expectations if given."""
    expected = [
        e if isinstance(e, ExpectedToolCall) else ExpectedToolCall.model_validate(e) for e in expected_tools or []
    ]
    issues: list[ToolIssue] = []
    source = target = None
    if expected:
        source = check_tool_calls(
            source_calls, expected, side="source", ordered=ordered, allow_extra=allow_extra, tools=tools
        )
        target = check_tool_calls(
            target_calls, expected, side="target", ordered=ordered, allow_extra=allow_extra, tools=tools
        )
        issues += source.issues + target.issues
    s_names = [c.tool_name for c in source_calls]
    t_names = [c.tool_name for c in target_calls]
    same_tools = sorted(s_names) == sorted(t_names) if not ordered else s_names == t_names
    if len(s_names) != len(t_names):
        issues.append(
            ToolIssue(
                side="both", kind="different_count", detail=f"source made {len(s_names)} call(s), target {len(t_names)}"
            )
        )
    elif not same_tools:
        issues.append(ToolIssue(side="both", kind="different_tool", detail=f"source {s_names} vs target {t_names}"))
    same_arguments = same_tools
    if same_tools:
        pairs = zip(
            sorted(source_calls, key=lambda c: c.tool_name),
            sorted(target_calls, key=lambda c: c.tool_name),
            strict=True,
        )
        for a, b in pairs:
            if (a.arguments or {}) != (b.arguments or {}):
                same_arguments = False
                issues.append(
                    ToolIssue(side="both", kind="different_arguments", tool=a.tool_name, detail="arguments differ")
                )
    return ToolCallComparison(
        source=source, target=target, same_tools=same_tools, same_arguments=same_arguments, issues=issues
    )
