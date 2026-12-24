"""Deterministic evaluators.

Each evaluator turns one assertion and one normalized response into an
:class:`~wisen_modelmigration.models.results.EvaluationResult`. Rules:

* an evaluator that cannot reach a verdict returns ``ERROR`` (or ``INCONCLUSIVE``) - never
  ``PASS``;
* datasets can only *reference* evaluators by type; custom Python checks must be registered
  in code with :func:`register_assertion`. Code embedded in dataset files is never executed;
* regular expressions are length-limited, screened for nested quantifiers and run with a
  time limit.
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..exceptions import UnsafeAssertionError
from ..models.configuration import RequestPolicy
from ..models.datasets import AssertionSpec, ExpectedToolCall, TestCase
from ..models.responses import NormalizedResponse
from ..models.results import Category, EvaluationResult, EvaluationStatus
from .structured import evaluate_schema, get_path, is_missing
from .tools import check_tool_calls

PASS, FAIL, ERROR, SKIPPED, INCONCLUSIVE = (
    EvaluationStatus.PASS,
    EvaluationStatus.FAIL,
    EvaluationStatus.ERROR,
    EvaluationStatus.SKIPPED,
    EvaluationStatus.INCONCLUSIVE,
)

MAX_REGEX_PATTERN = 512
MAX_REGEX_INPUT = 100_000
REGEX_TIMEOUT_SECONDS = 1.0
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)\s*[+*{]")
_REGEX_FLAGS = {"IGNORECASE": re.IGNORECASE, "MULTILINE": re.MULTILINE, "DOTALL": re.DOTALL}


@dataclass
class Context:
    case: TestCase
    response: NormalizedResponse
    policy: RequestPolicy


Evaluator = Callable[[AssertionSpec, Context], tuple[EvaluationStatus, Any, Any, str | None]]


@dataclass(frozen=True)
class EvaluatorInfo:
    type: str
    version: str
    category: Category
    fn: Evaluator
    builtin: bool = True


_REGISTRY: dict[str, EvaluatorInfo] = {}
_CUSTOM: dict[str, Callable[..., Any]] = {}


def _register(type_: str, category: Category, version: str = "1") -> Callable[[Evaluator], Evaluator]:
    def deco(fn: Evaluator) -> Evaluator:
        _REGISTRY[type_] = EvaluatorInfo(type_, version, category, fn)
        return fn

    return deco


def register_assertion(name: str, fn: Callable[..., Any], *, replace: bool = False) -> None:
    """Register a trusted, local custom assertion.

    ``fn(response, case, **params)`` returns ``bool`` or ``(bool, reason)``. Datasets refer to it
    with ``{"type": "custom", "name": "<name>", ...params}``.
    """
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$", name):
        raise ValueError("custom assertion names must be identifiers (letters, digits, _ . -)")
    if name in _CUSTOM and not replace:
        raise ValueError(f"custom assertion {name!r} is already registered")
    _CUSTOM[name] = fn


def unregister_assertion(name: str) -> None:
    _CUSTOM.pop(name, None)


def registered_custom_assertions() -> list[str]:
    return sorted(_CUSTOM)


def evaluator_types() -> list[str]:
    return sorted(_REGISTRY)


def evaluator_versions() -> dict[str, str]:
    return {k: v.version for k, v in sorted(_REGISTRY.items())}


# ------------------------------------------------------------------------------ text helpers


def _text(ctx: Context) -> str | None:
    return ctx.response.text


def _normalize_ws(text: str) -> str:
    return " ".join(text.split())


def _structured(ctx: Context) -> tuple[Any, str | None]:
    if ctx.response.structured is not None:
        return ctx.response.structured, None
    if ctx.response.text is None:
        return None, "no text output"
    result = evaluate_schema(ctx.response.text, {})
    if not result.parsed:
        return None, result.errors[0] if result.errors else "output is not JSON"
    return result.value, None


def _no_text(expected: Any) -> tuple[EvaluationStatus, Any, Any, str]:
    return FAIL, expected, None, "the response has no text output"


# ------------------------------------------------------------------------------- evaluators


@_register("exact", "output")
def _exact(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    expected = spec.params.get("expected")
    if not isinstance(expected, str):
        return ERROR, expected, None, "exact needs a string 'expected'"
    text = _text(ctx)
    if text is None:
        return _no_text(expected)
    actual = text.strip() if spec.params.get("strip", True) else text
    return (PASS, expected, actual, None) if actual == expected else (FAIL, expected, actual, "output differs")


@_register("case_insensitive", "output")
def _case_insensitive(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    expected = spec.params.get("expected")
    if not isinstance(expected, str):
        return ERROR, expected, None, "case_insensitive needs a string 'expected'"
    text = _text(ctx)
    if text is None:
        return _no_text(expected)
    ok = text.strip().casefold() == expected.strip().casefold()
    return (PASS if ok else FAIL), expected, text.strip(), None if ok else "output differs (case-insensitive)"


@_register("normalized", "output")
def _normalized(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    expected = spec.params.get("expected")
    if not isinstance(expected, str):
        return ERROR, expected, None, "normalized needs a string 'expected'"
    text = _text(ctx)
    if text is None:
        return _no_text(expected)
    ok = _normalize_ws(text).casefold() == _normalize_ws(expected).casefold()
    return (
        (PASS if ok else FAIL),
        expected,
        _normalize_ws(text),
        None if ok else "output differs (whitespace/case normalized)",
    )


@_register("contains", "output")
def _contains(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    value = spec.params.get("value")
    if not isinstance(value, str):
        return ERROR, value, None, "contains needs a string 'value'"
    text = _text(ctx)
    if text is None:
        return _no_text(value)
    cs = spec.params.get("case_sensitive", False)
    ok = value in text if cs else value.casefold() in text.casefold()
    return (PASS if ok else FAIL), value, None, None if ok else "value not found in output"


@_register("not_contains", "output")
def _not_contains(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    value = spec.params.get("value")
    if not isinstance(value, str):
        return ERROR, value, None, "not_contains needs a string 'value'"
    text = _text(ctx) or ""
    cs = spec.params.get("case_sensitive", False)
    found = value in text if cs else value.casefold() in text.casefold()
    return (FAIL if found else PASS), f"not {value!r}", None, "forbidden value found in output" if found else None


@_register("keywords", "output")
def _keywords(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    words = spec.params.get("keywords")
    if not isinstance(words, list) or not words or not all(isinstance(w, str) for w in words):
        return ERROR, words, None, "keywords needs a non-empty list of strings"
    text = _text(ctx)
    if text is None:
        return _no_text(words)
    cs = spec.params.get("case_sensitive", False)
    hay = text if cs else text.casefold()
    present = [w for w in words if (w if cs else w.casefold()) in hay]
    missing = [w for w in words if w not in present]
    mode = spec.params.get("mode", "all")
    ok = not missing if mode == "all" else bool(present)
    return (
        (PASS if ok else FAIL),
        words,
        {"present": present, "missing": missing},
        None if ok else f"missing keywords: {missing}",
    )


@_register("max_length", "output")
def _max_length(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    limit = spec.params.get("chars")
    if not isinstance(limit, int) or limit < 0:
        return ERROR, limit, None, "max_length needs an integer 'chars'"
    text = _text(ctx) or ""
    ok = len(text) <= limit
    return (PASS if ok else FAIL), f"<= {limit} chars", len(text), None if ok else "output is too long"


@_register("json_valid", "structured")
def _json_valid(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    value, error = _structured(ctx)
    return (FAIL, "valid JSON", None, error) if error else (PASS, "valid JSON", type(value).__name__, None)


@_register("json_schema", "structured")
def _json_schema(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    schema = spec.params.get("schema")
    if not isinstance(schema, dict):
        return ERROR, None, None, "json_schema needs a 'schema' object"
    value, error = _structured(ctx)
    if error:
        return FAIL, "schema-valid JSON", None, error
    result = evaluate_schema(value, schema, parse_strings=False)
    if result.schema_error:
        return ERROR, "schema-valid JSON", None, result.schema_error
    return (
        (PASS, "schema-valid JSON", "valid", None)
        if result.valid
        else (FAIL, "schema-valid JSON", {"errors": result.errors, "missing": result.missing_fields}, result.errors[0])
    )


@_register("required_fields", "structured")
def _required_fields(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    fields = spec.params.get("fields")
    if not isinstance(fields, list) or not fields:
        return ERROR, fields, None, "required_fields needs a non-empty 'fields' list"
    value, error = _structured(ctx)
    if error:
        return FAIL, fields, None, error
    missing = [f for f in fields if is_missing(get_path(value, str(f)))]
    return (
        (PASS if not missing else FAIL),
        fields,
        {"missing": missing},
        None if not missing else f"missing fields: {missing}",
    )


_TYPES: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


@_register("field_types", "structured")
def _field_types(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    types = spec.params.get("types")
    if not isinstance(types, dict) or not types or any(t not in _TYPES for t in types.values()):
        return ERROR, types, None, f"field_types needs a 'types' map with values in {sorted(_TYPES)}"
    value, error = _structured(ctx)
    if error:
        return FAIL, types, None, error
    wrong = {}
    for path, type_name in types.items():
        found = get_path(value, path)
        if is_missing(found):
            wrong[path] = "missing"
        elif not _TYPES[type_name](found):
            wrong[path] = type(found).__name__
    return (PASS if not wrong else FAIL), types, wrong or None, None if not wrong else f"type mismatches: {wrong}"


@_register("field_equals", "structured")
def _field_equals(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    path = spec.params.get("path")
    if not isinstance(path, str) or "value" not in spec.params:
        return ERROR, None, None, "field_equals needs 'path' and 'value'"
    value, error = _structured(ctx)
    if error:
        return FAIL, spec.params["value"], None, error
    found = get_path(value, path)
    if is_missing(found):
        return FAIL, spec.params["value"], None, f"{path} is missing"
    ok = found == spec.params["value"]
    return (PASS if ok else FAIL), spec.params["value"], found, None if ok else f"{path} differs"


def _ambiguous_repetition(pattern: str) -> bool:
    """True if a repeated element contains another repeat or an alternation (parsed, not text-matched)."""
    try:
        from re import _parser as sre  # type: ignore[attr-defined]
    except ImportError:  # pragma: no cover - Python < 3.11 is not supported
        return False
    try:
        tree = sre.parse(pattern)
    except re.error:
        return False  # reported by re.compile below
    repeats = {"MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"}

    def walk(items: Any, inside_repeat: bool) -> bool:
        for op, av in items:
            name = str(op)
            if name in repeats:
                _low, high, sub = av
                if inside_repeat:
                    return True
                if (high > 1) and walk(sub, True):
                    return True
            elif name == "SUBPATTERN":
                if walk(av[-1], inside_repeat):
                    return True
            elif name == "BRANCH":
                if inside_repeat:
                    return True
                if any(walk(branch, inside_repeat) for branch in av[1]):
                    return True
            elif name in ("ASSERT", "ASSERT_NOT"):
                if walk(av[1], inside_repeat):
                    return True
        return False

    return walk(tree, False)


def check_regex_safety(pattern: Any) -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern:
        raise UnsafeAssertionError("regex needs a non-empty string 'pattern'")
    if len(pattern) > MAX_REGEX_PATTERN:
        raise UnsafeAssertionError(f"regex pattern longer than {MAX_REGEX_PATTERN} characters")
    if _NESTED_QUANTIFIER.search(pattern) or _ambiguous_repetition(pattern):
        raise UnsafeAssertionError(
            "regex repeats a group that itself contains a quantifier or an alternation (catastrophic backtracking risk)"
        )
    if re.search(r"\\[1-9]|\(\?P=", pattern):
        raise UnsafeAssertionError("regex backreferences are not allowed")
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise UnsafeAssertionError(f"invalid regex: {exc}") from None


def _run_with_timeout(fn: Callable[[], Any], timeout: float) -> tuple[bool, Any]:
    box: dict[str, Any] = {}

    def target() -> None:
        box["value"] = fn()

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        return False, None
    return True, box.get("value")


@_register("regex", "output")
def _regex(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    pattern = spec.params.get("pattern")
    try:
        check_regex_safety(pattern)
    except UnsafeAssertionError as exc:
        return ERROR, pattern, None, str(exc)
    flags = 0
    for name in spec.params.get("flags") or []:
        if name not in _REGEX_FLAGS:
            return ERROR, pattern, None, f"unknown regex flag {name!r}"
        flags |= _REGEX_FLAGS[name]
    compiled = re.compile(str(pattern), flags)
    text = _text(ctx)
    if text is None:
        return _no_text(pattern)
    truncated = len(text) > MAX_REGEX_INPUT
    subject = text[:MAX_REGEX_INPUT]
    full = bool(spec.params.get("full_match", False))
    done, match = _run_with_timeout(
        lambda: compiled.fullmatch(subject.strip()) if full else compiled.search(subject), REGEX_TIMEOUT_SECONDS
    )
    if not done:
        return ERROR, pattern, None, f"regex evaluation exceeded {REGEX_TIMEOUT_SECONDS}s"
    if match:
        return PASS, pattern, match.group(0)[:200], None
    if truncated:
        return INCONCLUSIVE, pattern, None, f"no match in the first {MAX_REGEX_INPUT} characters"
    return FAIL, pattern, None, "pattern did not match"


_NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?(?:[eE][-+]?\d+)?")


@_register("numeric_tolerance", "output")
def _numeric(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    expected = spec.params.get("expected")
    tolerance = spec.params.get("tolerance", 0)
    if not isinstance(expected, int | float) or not isinstance(tolerance, int | float) or tolerance < 0:
        return ERROR, expected, None, "numeric_tolerance needs numeric 'expected' and non-negative 'tolerance'"
    path = spec.params.get("path")
    if path:
        value, error = _structured(ctx)
        if error:
            return FAIL, expected, None, error
        found = get_path(value, str(path))
        if is_missing(found) or isinstance(found, bool) or not isinstance(found, int | float):
            return FAIL, expected, None if is_missing(found) else found, f"{path} is not a number"
        actual = float(found)
    else:
        text = _text(ctx)
        if text is None:
            return _no_text(expected)
        numbers = _NUMBER.findall(text)
        if len(numbers) != 1:
            return (
                INCONCLUSIVE,
                expected,
                numbers[:5],
                "output must contain exactly one number (or set 'path' for JSON output)",
            )
        actual = float(numbers[0].replace(",", "."))
    if not math.isfinite(actual):
        return FAIL, expected, actual, "not a finite number"
    allowed = abs(expected) * tolerance if spec.params.get("relative") else tolerance
    ok = abs(actual - expected) <= allowed
    return (PASS if ok else FAIL), f"{expected} ± {allowed}", actual, None if ok else "outside tolerance"


@_register("tool_call", "tool")
def _tool_call(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    try:
        exp = ExpectedToolCall.model_validate({k: v for k, v in spec.params.items() if k != "ordered"})
    except ValueError as exc:
        return ERROR, spec.params, None, f"invalid tool_call assertion: {exc}"
    check = check_tool_calls(
        ctx.response.tool_calls, [exp], side=ctx.response.side, allow_extra=True, tools=ctx.policy.tools
    )
    observed = [c.tool_name for c in ctx.response.tool_calls]
    return (PASS if check.conformant else FAIL), exp.name, observed, "; ".join(i.detail for i in check.issues) or None


@_register("tool_calls_match", "tool")
def _tool_calls_match(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    try:
        expected = [ExpectedToolCall.model_validate(e) for e in spec.params.get("calls") or []]
    except ValueError as exc:
        return ERROR, None, None, f"invalid expected tool calls: {exc}"
    check = check_tool_calls(
        ctx.response.tool_calls,
        expected,
        side=ctx.response.side,
        ordered=bool(spec.params.get("ordered", False)),
        allow_extra=bool(spec.params.get("allow_extra", False)),
        tools=ctx.policy.tools,
    )
    observed = [{"name": c.tool_name, "arguments": c.arguments} for c in ctx.response.tool_calls]
    reason = "; ".join(f"{i.kind}: {i.tool or ''} {i.detail}".strip() for i in check.issues[:5]) or None
    return (PASS if check.conformant else FAIL), [e.name for e in expected], observed, reason


@_register("tool_count", "tool")
def _tool_count(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    n = len(ctx.response.tool_calls)
    exact, low, high = spec.params.get("count"), spec.params.get("min"), spec.params.get("max")
    if exact is None and low is None and high is None:
        return ERROR, None, n, "tool_count needs count, min or max"
    ok = (exact is None or n == exact) and (low is None or n >= low) and (high is None or n <= high)
    return (PASS if ok else FAIL), {"count": exact, "min": low, "max": high}, n, None if ok else f"{n} tool call(s)"


@_register("no_tool_calls", "tool")
def _no_tool_calls(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    names = [c.tool_name for c in ctx.response.tool_calls]
    return (PASS if not names else FAIL), "no tool calls", names, None if not names else "unexpected tool calls"


@_register("outcome", "response")
def _outcome(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    expected = spec.params.get("expected")
    allowed = expected if isinstance(expected, list) else [expected]
    if not all(isinstance(a, str) for a in allowed):
        return ERROR, expected, None, "outcome needs 'expected' (a string or list of strings)"
    ok = ctx.response.outcome in allowed
    return (PASS if ok else FAIL), allowed, ctx.response.outcome, None if ok else "unexpected response outcome"


@_register("response_status", "response")
def _response_status(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    allowed = ["completed", "tool_handoff"]
    ok = ctx.response.outcome in allowed
    reason = None if ok else f"response {ctx.response.outcome} ({ctx.response.finish_reason or 'no reason'})"
    return (PASS if ok else FAIL), allowed, ctx.response.outcome, reason


@_register("custom", "custom")
def _custom(spec: AssertionSpec, ctx: Context) -> tuple[EvaluationStatus, Any, Any, str | None]:
    name = spec.params.get("name")
    fn = _CUSTOM.get(str(name))
    if fn is None:
        return ERROR, name, None, f"custom assertion {name!r} is not registered"
    params = {k: v for k, v in spec.params.items() if k != "name"}
    try:
        result = fn(ctx.response, ctx.case, **params)
    except Exception as exc:  # noqa: BLE001 - an evaluator error is reported, never counted as a pass
        return ERROR, name, None, f"custom assertion raised {type(exc).__name__}"
    if isinstance(result, tuple) and len(result) == 2:
        ok, reason = result
    else:
        ok, reason = result, None
    if not isinstance(ok, bool):
        return ERROR, name, None, "custom assertion must return a bool or (bool, reason)"
    return (PASS if ok else FAIL), name, None, None if ok else (str(reason) if reason else "custom assertion failed")


# --------------------------------------------------------------------------- spec derivation


def derive_assertions(case: TestCase, policy: RequestPolicy) -> list[AssertionSpec]:
    """Turn a test case's expectations into explicit assertions (in a stable order)."""
    specs: list[AssertionSpec] = []
    explicit_outcome = any(a.type == "outcome" for a in case.assertions)
    if not explicit_outcome:
        specs.append(AssertionSpec(type="response_status", id="response_status"))
    if case.expected_output is not None:
        specs.append(
            AssertionSpec(
                type=case.match,
                id="expected_output",
                critical=case.priority == "critical",
                params={"expected": case.expected_output},
            )
        )
    if case.expected_keywords:
        specs.append(
            AssertionSpec(type="keywords", id="expected_keywords", params={"keywords": case.expected_keywords})
        )
    schema = case.expected_schema or (policy.output_schema.json_schema if policy.output_schema else None)
    if schema is not None:
        specs.append(
            AssertionSpec(
                type="json_schema",
                id="expected_schema",
                critical=case.priority == "critical",
                params={"schema": schema},
            )
        )
    if case.expected_tool_calls:
        specs.append(
            AssertionSpec(
                type="tool_calls_match",
                id="expected_tool_calls",
                critical=case.priority == "critical",
                params={"calls": [e.model_dump() for e in case.expected_tool_calls]},
            )
        )
    if case.expect_no_tool_calls:
        specs.append(AssertionSpec(type="no_tool_calls", id="expect_no_tool_calls"))
    for index, spec in enumerate(case.assertions):
        specs.append(spec if spec.id else spec.model_copy(update={"id": f"{spec.type}#{index}"}))
    return specs


def run_assertion(spec: AssertionSpec, ctx: Context) -> EvaluationResult:
    info = _REGISTRY.get(spec.type)
    evaluator_id = spec.id or spec.type
    if info is None:
        return EvaluationResult(
            case_id=ctx.case.id,
            evaluator_id=evaluator_id,
            status=ERROR,
            reason=f"unknown assertion type {spec.type!r}",
            critical=spec.critical,
        )
    try:
        status, expected, observed, reason = info.fn(spec, ctx)
    except Exception as exc:  # noqa: BLE001 - evaluator failure, never a pass
        status, expected, observed, reason = ERROR, None, None, f"evaluator raised {type(exc).__name__}"
    return EvaluationResult(
        case_id=ctx.case.id,
        evaluator_id=evaluator_id,
        evaluator_version=info.version,
        category=info.category,
        status=status,
        expected=expected,
        observed=observed,
        reason=reason,
        evidence_ref=f"{ctx.response.side}/{ctx.case.id}/{ctx.response.repetition}",
        critical=spec.critical,
        weight=spec.weight,
    )


def validate_assertion(spec: AssertionSpec) -> list[str]:
    """Static checks used by dataset validation (no response needed)."""
    problems: list[str] = []
    if spec.type not in _REGISTRY:
        return [f"unknown assertion type {spec.type!r} (known: {', '.join(evaluator_types())})"]
    p = spec.params
    if spec.type == "regex":
        try:
            check_regex_safety(p.get("pattern"))
        except UnsafeAssertionError as exc:
            problems.append(str(exc))
        bad = [f for f in p.get("flags") or [] if f not in _REGEX_FLAGS]
        if bad:
            problems.append(f"unknown regex flags {bad}")
    elif spec.type == "custom":
        if "code" in p or "source" in p or "expression" in p:
            problems.append("custom assertions cannot embed code; register a Python function instead")
        if not isinstance(p.get("name"), str):
            problems.append("custom assertions need a 'name'")
    elif spec.type == "json_schema":
        from ..compatibility.schemas import analyze_schema

        analysis = analyze_schema(p.get("schema"))
        problems += analysis.errors
    elif spec.type in ("exact", "case_insensitive", "normalized") and not isinstance(p.get("expected"), str):
        problems.append(f"{spec.type} needs a string 'expected'")
    elif spec.type == "keywords" and not (isinstance(p.get("keywords"), list) and p.get("keywords")):
        problems.append("keywords needs a non-empty 'keywords' list")
    return problems
