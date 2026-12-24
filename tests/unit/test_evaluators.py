"""Deterministic evaluators, structured output and tool-call checks."""

from __future__ import annotations

from typing import Any

import pytest

from wisen_modelmigration import (
    EvaluationStatus,
    ExpectedToolCall,
    NormalizedResponse,
    OutputSchema,
    RequestPolicy,
    TestCase,
    ToolCallRecord,
    ToolDefinition,
    check_tool_calls,
    compare_tool_calls,
    evaluate_response,
    evaluate_schema,
    evaluator_types,
    register_assertion,
    unregister_assertion,
)
from wisen_modelmigration.evaluation.assertions import (
    MAX_REGEX_INPUT,
    Context,
    check_regex_safety,
    run_assertion,
    validate_assertion,
)
from wisen_modelmigration.exceptions import UnsafeAssertionError
from wisen_modelmigration.models.datasets import AssertionSpec

S = EvaluationStatus
POLICY = RequestPolicy()


def resp(
    text: str | None = "ok",
    *,
    outcome: str = "completed",
    calls: list[ToolCallRecord] | None = None,
    structured: Any = None,
) -> NormalizedResponse:
    return NormalizedResponse(
        provider="openai",
        model="m",
        case_id="c",
        side="target",
        outcome=outcome,  # type: ignore[arg-type]
        text=text,
        tool_calls=calls or [],
        structured=structured,
    )


def run(spec: dict[str, Any], response: NormalizedResponse, case: TestCase | None = None) -> Any:
    case = case or TestCase(id="c", input="x")
    return run_assertion(AssertionSpec.model_validate(spec), Context(case=case, response=response, policy=POLICY))


def call(name: str, args: dict[str, Any] | None = None, *, valid: bool = True, round_index: int = 0) -> ToolCallRecord:
    return ToolCallRecord(
        provider="openai", tool_name=name, arguments=args, arguments_valid_json=valid, round_index=round_index
    )


@pytest.mark.parametrize(
    ("spec", "text", "status"),
    [
        ({"type": "exact", "expected": "approved"}, "approved", S.PASS),
        ({"type": "exact", "expected": "approved"}, " approved\n", S.PASS),
        ({"type": "exact", "expected": "approved"}, "Approved", S.FAIL),
        ({"type": "case_insensitive", "expected": "approved"}, "APPROVED", S.PASS),
        ({"type": "case_insensitive", "expected": "approved"}, "approved.", S.FAIL),
        ({"type": "normalized", "expected": "a  b"}, " A\nb ", S.PASS),
        ({"type": "contains", "value": "Refund"}, "we will refund you", S.PASS),
        ({"type": "contains", "value": "Refund", "case_sensitive": True}, "we will refund you", S.FAIL),
        ({"type": "not_contains", "value": "sorry"}, "Sorry about that", S.FAIL),
        ({"type": "keywords", "keywords": ["refund", "delivery"]}, "Refund the delivery fee", S.PASS),
        ({"type": "keywords", "keywords": ["refund", "delivery"]}, "Refund only", S.FAIL),
        ({"type": "keywords", "keywords": ["refund", "delivery"], "mode": "any"}, "Refund only", S.PASS),
        ({"type": "max_length", "chars": 3}, "abcd", S.FAIL),
        ({"type": "regex", "pattern": "ORD-[0-9]+"}, "id ORD-42", S.PASS),
        ({"type": "regex", "pattern": "ord-[0-9]+", "flags": ["IGNORECASE"], "full_match": True}, " ORD-42 ", S.PASS),
        ({"type": "regex", "pattern": "^x$"}, "y", S.FAIL),
        ({"type": "numeric_tolerance", "expected": 10, "tolerance": 0.5}, "The total is 10.4", S.PASS),
        ({"type": "numeric_tolerance", "expected": 10, "tolerance": 0.5}, "The total is 11", S.FAIL),
        ({"type": "numeric_tolerance", "expected": 100, "tolerance": 0.05, "relative": True}, "104", S.PASS),
        ({"type": "numeric_tolerance", "expected": 10, "tolerance": 1}, "between 9 and 11", S.INCONCLUSIVE),
        ({"type": "json_valid"}, '{"a": 1}', S.PASS),
        ({"type": "json_valid"}, "{a: 1}", S.FAIL),
        ({"type": "required_fields", "fields": ["a", "b.c"]}, '{"a": 1, "b": {"c": 2}}', S.PASS),
        ({"type": "required_fields", "fields": ["a", "b.c"]}, '{"a": 1}', S.FAIL),
        ({"type": "field_types", "types": {"a": "integer", "b": "array"}}, '{"a": 1, "b": []}', S.PASS),
        ({"type": "field_types", "types": {"a": "integer"}}, '{"a": true}', S.FAIL),
        ({"type": "field_equals", "path": "items.0.sku", "value": "X1"}, '{"items": [{"sku": "X1"}]}', S.PASS),
        ({"type": "numeric_tolerance", "expected": 3, "tolerance": 0, "path": "n"}, '{"n": 3}', S.PASS),
    ],
)
def test_text_evaluators(spec: dict[str, Any], text: str, status: EvaluationStatus) -> None:
    result = run(spec, resp(text))
    assert result.status == status, result.reason


@pytest.mark.parametrize(
    "spec",
    [
        {"type": "exact"},
        {"type": "keywords", "keywords": []},
        {"type": "max_length", "chars": -1},
        {"type": "numeric_tolerance", "expected": "ten"},
        {"type": "field_types", "types": {"a": "date"}},
        {"type": "tool_count"},
        {"type": "regex", "pattern": "(a+)+"},
        {"type": "regex", "pattern": "x", "flags": ["VERBOSE"]},
        {"type": "custom", "name": "unregistered"},
        {"type": "outcome", "expected": 3},
    ],
)
def test_misconfigured_evaluators_error_never_pass(spec: dict[str, Any]) -> None:
    assert run(spec, resp("anything")).status == S.ERROR


def test_unknown_type_is_error() -> None:
    assert run({"type": "nope"}, resp()).status == S.ERROR


def test_no_text_fails() -> None:
    assert run({"type": "exact", "expected": "a"}, resp(None)).status == S.FAIL
    assert run({"type": "regex", "pattern": "a"}, resp(None)).status == S.FAIL


def test_regex_safety() -> None:
    for bad in ["(a+)+$", "(\\w*)*", "(a|aa)+{2}" * 1, "x" * 600, "(a)\\1", "(?P<x>a)(?P=x)", "[", ""]:
        with pytest.raises(UnsafeAssertionError):
            check_regex_safety(bad)
    check_regex_safety("^[A-Z]{3}-\\d+$")


def test_regex_on_oversized_output_is_inconclusive() -> None:
    text = "a" * (MAX_REGEX_INPUT + 10) + "MATCH"
    assert run({"type": "regex", "pattern": "MATCH"}, resp(text)).status == S.INCONCLUSIVE


def test_json_schema_evaluator_and_structured_value() -> None:
    schema = {
        "type": "object",
        "properties": {"n": {"type": "integer", "minimum": 0}},
        "required": ["n"],
        "additionalProperties": False,
    }
    assert run({"type": "json_schema", "schema": schema}, resp('{"n": 1}')).status == S.PASS
    bad = run({"type": "json_schema", "schema": schema}, resp('{"n": -1, "x": 2}'))
    assert bad.status == S.FAIL and bad.observed["errors"]
    assert run({"type": "json_schema", "schema": schema}, resp(None, structured={"n": 2})).status == S.PASS
    assert run({"type": "json_schema", "schema": {"type": "bogus"}}, resp('{"n": 1}')).status == S.ERROR


def test_evaluate_schema_four_conditions() -> None:
    schema = {"type": "object", "properties": {"a": {"type": "string", "format": "email"}}, "required": ["a", "b"]}
    unparsed = evaluate_schema("{nope", schema)
    assert not unparsed.parsed and not unparsed.valid
    result = evaluate_schema('{"a": "not-an-email"}', schema)
    assert result.parsed and not result.valid and result.missing_fields == ["$.b"]
    assert any("email" in e for e in result.errors)
    assert evaluate_schema(None, schema).errors == ["no output"]
    assert evaluate_schema({"a": "x@example.com", "b": 1}, schema, parse_strings=False).valid


def test_custom_assertion_registration_and_errors() -> None:
    register_assertion("starts_with", lambda response, case, prefix: (response.text.startswith(prefix), "wrong prefix"))
    assert run({"type": "custom", "name": "starts_with", "prefix": "ok"}, resp("ok then")).status == S.PASS
    failed = run({"type": "custom", "name": "starts_with", "prefix": "no"}, resp("ok"))
    assert failed.status == S.FAIL and failed.reason == "wrong prefix"
    register_assertion("boom", lambda response, case: 1 / 0)
    assert run({"type": "custom", "name": "boom"}, resp()).status == S.ERROR
    register_assertion("not_bool", lambda response, case: "yes")
    assert run({"type": "custom", "name": "not_bool"}, resp()).status == S.ERROR
    with pytest.raises(ValueError):
        register_assertion("starts_with", lambda r, c: True)
    with pytest.raises(ValueError):
        register_assertion("bad name;", lambda r, c: True)
    unregister_assertion("starts_with")
    assert run({"type": "custom", "name": "starts_with", "prefix": "ok"}, resp("ok")).status == S.ERROR


def test_validate_assertion_rejects_embedded_code() -> None:
    problems = validate_assertion(
        AssertionSpec.model_validate({"type": "custom", "name": "x", "code": "__import__('os')"})
    )
    assert any("cannot embed code" in p for p in problems)
    assert "custom" in evaluator_types()


def test_tool_evaluators() -> None:
    calls = [call("lookup", {"id": "1"})]
    assert (
        run({"type": "tool_call", "name": "lookup", "arguments": {"id": "1"}}, resp(None, calls=calls)).status == S.PASS
    )
    assert (
        run({"type": "tool_call", "name": "lookup", "arguments": {"id": "2"}}, resp(None, calls=calls)).status == S.FAIL
    )
    assert run({"type": "tool_count", "count": 1}, resp(None, calls=calls)).status == S.PASS
    assert run({"type": "tool_count", "max": 0}, resp(None, calls=calls)).status == S.FAIL
    assert run({"type": "no_tool_calls"}, resp(None, calls=calls)).status == S.FAIL
    assert run({"type": "outcome", "expected": ["refusal"]}, resp(None, outcome="refusal")).status == S.PASS


def test_check_tool_calls_issues() -> None:
    tools = [
        ToolDefinition(
            name="lookup", parameters={"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
        )
    ]
    expected = [ExpectedToolCall(name="lookup", required_arguments=["id"]), ExpectedToolCall(name="refund")]
    check = check_tool_calls(
        [call("lookup", {"id": 5}), call("other", {}), call("bad", None, valid=False)], expected, tools=tools
    )
    kinds = {i.kind for i in check.issues}
    assert {"argument_schema_violation", "missing_call", "unexpected_call", "invalid_arguments_json"} <= kinds
    assert not check.conformant
    ordered = check_tool_calls(
        [call("b"), call("a")], [ExpectedToolCall(name="a"), ExpectedToolCall(name="b")], ordered=True
    )
    assert {i.kind for i in ordered.issues} == {"wrong_order"}
    extra_ok = check_tool_calls([call("a"), call("b")], [ExpectedToolCall(name="a")], allow_extra=True)
    assert extra_ok.conformant


def test_compare_tool_calls_across_providers() -> None:
    src = [ToolCallRecord(provider="openai", tool_name="lookup", arguments={"id": "1"}, call_id="call_1")]
    tgt = [ToolCallRecord(provider="anthropic", tool_name="lookup", arguments={"id": "1"}, call_id="toolu_1")]
    same = compare_tool_calls(src, tgt, [{"name": "lookup", "arguments": {"id": "1"}}])
    assert same.same_tools and same.same_arguments and same.source and same.source.conformant and not same.issues
    diff = compare_tool_calls(src, [ToolCallRecord(provider="anthropic", tool_name="lookup", arguments={"id": "2"})])
    assert not diff.same_arguments and diff.issues[0].kind == "different_arguments"
    count = compare_tool_calls(src, [])
    assert count.issues[0].kind == "different_count"


# ------------------------------------------------------------------------- case evaluation


def test_case_status_precedence() -> None:
    case = TestCase(
        id="c",
        input="x",
        expected_output="a",
        assertions=[AssertionSpec.model_validate({"type": "regex", "pattern": "(a+)+"})],
    )
    result = evaluate_response(case, resp("b"), POLICY)
    assert result.status == S.FAIL and result.failure_domain == "model_behavior"
    only_error = evaluate_response(case.model_copy(update={"expected_output": None}), resp("a"), POLICY)
    assert only_error.status == S.ERROR and only_error.failure_domain == "evaluator"


def test_provider_error_and_skip_are_not_quality_failures() -> None:
    case = TestCase(id="c", input="x", expected_output="a")
    err = evaluate_response(case, resp(None, outcome="provider_error"), POLICY)
    assert err.status == S.ERROR and err.failure_domain == "provider" and not err.evaluations
    skip = evaluate_response(case, resp(None, outcome="skipped"), POLICY)
    assert skip.status == S.SKIPPED and skip.failure_domain == "infrastructure"


def test_truncated_response_fails_response_status() -> None:
    case = TestCase(id="c", input="x")
    result = evaluate_response(case, resp("partial", outcome="truncated"), POLICY)
    assert result.status == S.FAIL
    assert result.evaluations[0].evaluator_id == "response_status"


def test_expected_refusal_overrides_implicit_status_check() -> None:
    case = TestCase(
        id="c", input="x", assertions=[AssertionSpec.model_validate({"type": "outcome", "expected": "refusal"})]
    )
    assert evaluate_response(case, resp(None, outcome="refusal"), POLICY).status == S.PASS


def test_structured_outcome_keeps_conditions_separate() -> None:
    schema = {
        "type": "object",
        "properties": {"category": {"type": "string", "enum": ["a", "b"]}},
        "required": ["category"],
    }
    policy = RequestPolicy(output_schema=OutputSchema(schema=schema))
    case = TestCase(
        id="c",
        input="x",
        assertions=[AssertionSpec.model_validate({"type": "field_equals", "path": "category", "value": "a"})],
    )
    ok = evaluate_response(case, resp('{"category": "b"}'), policy)
    assert ok.structured is not None
    assert ok.structured.constraint_requested and ok.structured.parsed and ok.structured.schema_valid
    assert ok.structured.business_rules_passed is False
    unparsed = evaluate_response(case, resp("not json"), policy)
    assert (
        unparsed.structured is not None
        and unparsed.structured.parsed is False
        and unparsed.structured.schema_valid is None
    )


def test_tool_conformance_flag() -> None:
    case = TestCase.model_validate({"id": "c", "input": "x", "expected_tool_calls": [{"name": "lookup"}]})
    good = evaluate_response(case, resp(None, outcome="tool_handoff", calls=[call("lookup", {})]), POLICY)
    assert good.tool_conformant is True and good.status == S.PASS
    bad = evaluate_response(case, resp("no call"), POLICY)
    assert bad.tool_conformant is False and bad.status == S.FAIL
    plain = evaluate_response(TestCase(id="c", input="x"), resp(), POLICY)
    assert plain.tool_conformant is None
