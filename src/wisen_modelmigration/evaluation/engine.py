"""Evaluate one normalized response against one test case.

Case status precedence: provider error or skip first (no verdict on the model), then
FAIL > ERROR > INCONCLUSIVE > PASS among evaluator results. An evaluator error therefore
can never turn into a pass.
"""

from __future__ import annotations

from ..models.configuration import RequestPolicy
from ..models.datasets import TestCase
from ..models.responses import NormalizedResponse
from ..models.results import EvaluationResult, EvaluationStatus, SideCaseResult, StructuredOutcome
from .assertions import Context, derive_assertions, run_assertion
from .structured import evaluate_schema
from .tools import annotate_schema_validity

_TOOL_IDS = {"expected_tool_calls", "expect_no_tool_calls"}


def _structured_outcome(
    case: TestCase, response: NormalizedResponse, policy: RequestPolicy, results: list[EvaluationResult]
) -> StructuredOutcome | None:
    schema = case.expected_schema or (policy.output_schema.json_schema if policy.output_schema else None)
    if schema is None:
        return None
    requested = bool(policy.output_schema and policy.output_schema.enforce_with_provider)
    if response.structured is not None:
        validation = evaluate_schema(response.structured, schema, parse_strings=False)
    else:
        validation = evaluate_schema(response.text, schema)
    business = [
        r
        for r in results
        if r.category in ("structured", "custom")
        and r.evaluator_id != "expected_schema"
        and r.status in (EvaluationStatus.PASS, EvaluationStatus.FAIL)
    ]
    return StructuredOutcome(
        constraint_requested=requested,
        parsed=validation.parsed,
        schema_valid=validation.valid if validation.parsed and not validation.schema_error else None,
        business_rules_passed=all(r.status == EvaluationStatus.PASS for r in business) if business else None,
        missing_fields=validation.missing_fields,
        errors=validation.errors[:5] or ([validation.schema_error] if validation.schema_error else []),
    )


def evaluate_response(case: TestCase, response: NormalizedResponse, policy: RequestPolicy) -> SideCaseResult:
    if response.tool_calls and policy.tools:
        response = response.model_copy(
            update={"tool_calls": annotate_schema_validity(response.tool_calls, policy.tools)}
        )
    if response.outcome == "skipped":
        return SideCaseResult(
            case_id=case.id,
            side=response.side,
            repetition=response.repetition,
            status=EvaluationStatus.SKIPPED,
            failure_domain="infrastructure",
            critical=case.critical,
            response=response,
        )
    if response.outcome == "provider_error":
        return SideCaseResult(
            case_id=case.id,
            side=response.side,
            repetition=response.repetition,
            status=EvaluationStatus.ERROR,
            failure_domain="provider",
            critical=case.critical,
            response=response,
        )
    ctx = Context(case=case, response=response, policy=policy)
    results = [run_assertion(spec, ctx) for spec in derive_assertions(case, policy)]
    statuses = {r.status for r in results}
    if EvaluationStatus.FAIL in statuses:
        status, domain = EvaluationStatus.FAIL, "model_behavior"
    elif EvaluationStatus.ERROR in statuses:
        status, domain = EvaluationStatus.ERROR, "evaluator"
    elif EvaluationStatus.INCONCLUSIVE in statuses:
        status, domain = EvaluationStatus.INCONCLUSIVE, None
    elif EvaluationStatus.PASS in statuses:
        status, domain = EvaluationStatus.PASS, None
    else:
        status, domain = EvaluationStatus.SKIPPED, None
    tool_results = [r for r in results if r.category == "tool"]
    has_tool_expectations = bool(tool_results) or bool(_TOOL_IDS & {r.evaluator_id for r in results})
    tool_conformant = (
        all(r.status == EvaluationStatus.PASS for r in tool_results) if has_tool_expectations and tool_results else None
    )
    return SideCaseResult(
        case_id=case.id,
        side=response.side,
        repetition=response.repetition,
        status=status,
        failure_domain=domain,
        critical=case.critical,
        evaluations=results,
        structured=_structured_outcome(case, response, policy, results),
        tool_conformant=tool_conformant,
        response=response,
    )
