"""Dataset validation beyond the model's structural checks."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from ..compatibility.schemas import analyze_schema
from ..models.configuration import RequestPolicy
from ..models.datasets import MigrationDataset

MAX_TEXT = 1_000_000


class DatasetProblem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    severity: Literal["error", "warning"]
    case_id: str | None
    message: str


def validate_dataset(dataset: MigrationDataset, policy: RequestPolicy | None = None) -> list[DatasetProblem]:
    """Return problems. Errors block evaluation; warnings do not."""
    from ..evaluation.assertions import registered_custom_assertions, validate_assertion

    problems: list[DatasetProblem] = []
    policy = policy or RequestPolicy()
    tool_names = {t.name for t in policy.tools}
    custom = set(registered_custom_assertions())

    def err(case_id: str | None, message: str) -> None:
        problems.append(DatasetProblem(severity="error", case_id=case_id, message=message))

    def warn(case_id: str | None, message: str) -> None:
        problems.append(DatasetProblem(severity="warning", case_id=case_id, message=message))

    if not dataset.cases:
        err(None, "the dataset has no cases")
    for case in dataset.cases:
        cid = case.id
        texts = [case.input] if isinstance(case.input, str) else [t.content or "" for t in case.input]
        if any(len(t) > MAX_TEXT for t in texts) or len(case.context or "") > MAX_TEXT:
            err(cid, f"input or context longer than {MAX_TEXT} characters")
        if any("\x00" in t for t in texts):
            err(cid, "input contains NUL characters")
        if case.expected_schema is not None:
            analysis = analyze_schema(case.expected_schema)
            for e in analysis.errors:
                err(cid, f"expected_schema: {e}")
        for spec in case.assertions:
            for message in validate_assertion(spec):
                err(cid, f"assertion {spec.id or spec.type}: {message}")
            if spec.type == "custom" and spec.params.get("name") not in custom:
                err(cid, f"custom assertion {spec.params.get('name')!r} is not registered in this process")
        for exp in case.expected_tool_calls:
            if tool_names and exp.name not in tool_names:
                err(cid, f"expected tool {exp.name!r} is not defined in request_policy.tools")
            if exp.argument_schema is not None:
                for e in analyze_schema(exp.argument_schema).errors:
                    err(cid, f"argument_schema for {exp.name}: {e}")
        for fixture in case.tool_fixtures:
            if tool_names and fixture.tool not in tool_names:
                err(cid, f"tool fixture for unknown tool {fixture.tool!r}")
        if (case.expected_tool_calls or case.tool_fixtures) and not policy.tools:
            warn(cid, "the case expects tool calls but request_policy defines no tools")
        if isinstance(case.input, list):
            calls = {t.call_id for t in case.input if t.role == "tool_call"}
            for turn in case.input:
                if turn.role == "tool_result" and turn.call_id not in calls:
                    err(cid, f"tool_result {turn.call_id!r} has no matching tool_call")
            if case.input[0].role not in ("user",):
                err(cid, "a conversation must start with a user turn")
        has_expectation = any(
            (
                case.expected_output is not None,
                case.expected_keywords,
                case.expected_schema is not None,
                case.expected_tool_calls,
                case.expect_no_tool_calls,
                case.assertions,
                policy.output_schema is not None,
            )
        )
        if not has_expectation:
            warn(cid, "the case has no expectations; only the response status will be checked")
        if case.priority == "critical" and not has_expectation:
            err(cid, "critical cases need at least one explicit expectation")
    return problems
