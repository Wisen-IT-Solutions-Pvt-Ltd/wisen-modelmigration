"""Provider adapters against recorded, SDK-validated fixtures (no network)."""

from __future__ import annotations

import json

import pytest
from helpers import fixture

from wisen_modelmigration import (
    ConversationTurn,
    ModelTarget,
    NamedToolChoice,
    OutputSchema,
    RequestPolicy,
    TestCase,
    ToolDefinition,
)
from wisen_modelmigration.exceptions import ConfigurationError, ProviderError
from wisen_modelmigration.providers.anthropic import AnthropicMessagesAdapter
from wisen_modelmigration.providers.base import get_adapter, normalize_sdk_error, to_plain
from wisen_modelmigration.providers.openai import OpenAIResponsesAdapter

OA = OpenAIResponsesAdapter()
AN = AnthropicMessagesAdapter()
TOOL = ToolDefinition(
    name="get_order_status",
    description="Order status",
    parameters={
        "type": "object",
        "properties": {"order_id": {"type": "string"}},
        "required": ["order_id"],
        "additionalProperties": False,
    },
    strict=True,
)
SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}


# --------------------------------------------------------------------------------- OpenAI


def norm_oa(name: str, expects_json: bool = False):  # type: ignore[no-untyped-def]
    return OA.normalize_response(fixture(name), case_id="c", side="source", expects_json=expects_json)


def test_openai_text_completion() -> None:
    r = norm_oa("openai/text_completed.json")
    assert r.outcome == "completed" and r.text == "billing" and r.response_id == "resp_text"
    assert r.usage is not None and r.usage.input_tokens == 120 and r.usage.uncached_input_tokens == 120


def test_openai_function_call() -> None:
    r = norm_oa("openai/function_call.json")
    assert r.outcome == "tool_handoff"
    call = r.tool_calls[0]
    assert call.tool_name == "get_order_status" and call.arguments == {"order_id": "demo-123"}
    assert call.call_id == "call_fixture_1" and call.arguments_valid_json


def test_openai_structured_output_and_cache_usage() -> None:
    r = norm_oa("openai/structured.json", expects_json=True)
    assert r.structured["category"] == "billing"
    assert r.usage is not None and r.usage.cache_read_tokens == 256 and r.usage.reasoning_tokens == 12


def test_openai_refusal_incomplete_and_bad_arguments() -> None:
    assert norm_oa("openai/refusal.json").outcome == "refusal"
    inc = norm_oa("openai/incomplete.json", expects_json=True)
    assert inc.outcome == "truncated" and inc.structured is None and inc.structured_parse_error
    bad = norm_oa("openai/bad_arguments.json")
    assert not bad.tool_calls[0].arguments_valid_json and bad.tool_calls[0].raw_arguments


def test_openai_reasoning_items_are_counted_not_stored() -> None:
    r = norm_oa("openai/reasoning_then_text.json")
    assert r.text == "The order shipped yesterday."
    assert r.provider_metadata["reasoning_items"] == 1
    assert "summary" not in json.dumps(r.provider_metadata)


def test_openai_failed_and_unknown_status() -> None:
    body = fixture("openai/text_completed.json") | {
        "status": "failed",
        "error": {"code": "server_error", "message": "x"},
    }
    assert OA.normalize_response(body, case_id="c", side="source").outcome == "provider_error"
    weird = fixture("openai/text_completed.json") | {"status": "mystery"}
    assert OA.normalize_response(weird, case_id="c", side="source").outcome == "unsupported_output"


def test_openai_request_rendering() -> None:
    target = ModelTarget(provider="openai", model="m", request_parameters={"reasoning": {"effort": "low"}})
    policy = RequestPolicy(
        instructions="Be brief.",
        tools=[TOOL],
        tool_choice=NamedToolChoice(name="get_order_status"),
        parallel_tool_calls=False,
        output_schema=OutputSchema(schema=SCHEMA, name="answer"),
        max_output_tokens=300,
    )
    req = OA.build_request(
        target, policy, TestCase(id="c", input="hi", context="ctx"), instructions=policy.instructions
    )
    assert req["instructions"] == "Be brief." and req["max_output_tokens"] == 300
    assert req["tools"][0] == {
        "type": "function",
        "name": "get_order_status",
        "parameters": TOOL.parameters,
        "description": "Order status",
        "strict": True,
    }
    assert req["tool_choice"] == {"type": "function", "name": "get_order_status"}
    assert req["parallel_tool_calls"] is False
    assert req["text"]["format"] == {"type": "json_schema", "name": "answer", "schema": SCHEMA, "strict": True}
    assert req["store"] is False and req["reasoning"] == {"effort": "low"}
    assert req["input"][0]["content"][0]["text"] == "ctx"
    _validate_openai_params(req)


def _validate_openai_params(req: dict) -> None:
    """The rendered request must be accepted by the SDK's request types."""
    pytest.importorskip("openai")
    import inspect

    from openai.resources.responses import Responses

    params = set(inspect.signature(Responses.create).parameters)
    assert set(req) <= params


def test_openai_native_conflict_rejected() -> None:
    target = ModelTarget(provider="openai", model="m", request_parameters={"text": {"format": {"type": "text"}}})
    policy = RequestPolicy(output_schema=OutputSchema(schema=SCHEMA))
    with pytest.raises(ConfigurationError):
        OA.build_request(target, policy, TestCase(id="c", input="x"), instructions=None)
    merged = OA.build_request(
        ModelTarget(provider="openai", model="m", request_parameters={"text": {"verbosity": "low"}}),
        policy,
        TestCase(id="c", input="x"),
        instructions=None,
    )
    assert merged["text"]["verbosity"] == "low" and "format" in merged["text"]


def test_openai_conversation_and_continuation() -> None:
    case = TestCase(
        id="c",
        input=[
            ConversationTurn(role="user", content="status?"),
            ConversationTurn(
                role="tool_call", tool_name="get_order_status", call_id="call_1", arguments={"order_id": "1"}
            ),
            ConversationTurn(role="tool_result", call_id="call_1", result={"status": "shipped"}),
        ],
    )
    req = OA.build_request(
        ModelTarget(provider="openai", model="m"), RequestPolicy(tools=[TOOL]), case, instructions=None
    )
    assert [i.get("type", i.get("role")) for i in req["input"]] == ["user", "function_call", "function_call_output"]
    raw = fixture("openai/function_call.json")
    call = OA.normalize_response(raw, case_id="c", side="source").tool_calls[0]
    nxt = OA.continue_request({"model": "m", "input": "status?"}, raw, [(call, {"status": "shipped"}, False)])
    assert nxt["input"][-1] == {
        "type": "function_call_output",
        "call_id": "call_fixture_1",
        "output": '{"status": "shipped"}',
    }
    assert nxt["input"][-2]["type"] == "function_call"


# ------------------------------------------------------------------------------ Anthropic


def norm_an(name: str, expects_json: bool = False):  # type: ignore[no-untyped-def]
    return AN.normalize_response(fixture(name), case_id="c", side="target", expects_json=expects_json)


def test_anthropic_text_and_tool_use() -> None:
    assert norm_an("anthropic/text_end_turn.json").text == "Billing"
    r = norm_an("anthropic/tool_use.json")
    assert r.outcome == "tool_handoff" and r.text == "Let me look that up."
    assert r.tool_calls[0].call_id == "toolu_fixture_1" and r.tool_calls[0].arguments == {"order_id": "demo-123"}


def test_anthropic_structured_and_cache_usage() -> None:
    r = norm_an("anthropic/structured.json", expects_json=True)
    assert r.structured["priority"] == "urgent"
    assert r.usage is not None and r.usage.input_tokens == 1350


def test_anthropic_stop_reasons() -> None:
    assert norm_an("anthropic/max_tokens.json").outcome == "truncated"
    refusal = norm_an("anthropic/refusal.json")
    assert refusal.outcome == "refusal" and refusal.provider_metadata["refusal_category"] == "cyber"
    for stop, outcome in [
        ("pause_turn", "incomplete"),
        ("model_context_window_exceeded", "truncated"),
        ("schema_enforcement_failed", "incomplete"),
        ("new_reason", "unsupported_output"),
    ]:
        body = fixture("anthropic/text_end_turn.json") | {"stop_reason": stop}
        assert AN.normalize_response(body, case_id="c", side="target").outcome == outcome


def test_anthropic_thinking_counted_not_stored() -> None:
    r = norm_an("anthropic/thinking_then_text.json")
    assert r.text == "The order shipped yesterday." and r.provider_metadata["thinking_blocks"] == 1
    assert "sig-fixture" not in r.model_dump_json()


def test_anthropic_request_rendering() -> None:
    policy = RequestPolicy(
        instructions="Be brief.",
        tools=[TOOL],
        tool_choice="required",
        parallel_tool_calls=False,
        output_schema=OutputSchema(schema=SCHEMA),
        max_output_tokens=256,
    )
    target = ModelTarget(provider="anthropic", model="m", request_parameters={"output_config": {"effort": "low"}})
    req = AN.build_request(target, policy, TestCase(id="c", input="hi", context="ctx"), instructions="Be brief.")
    assert req["system"] == "Be brief." and req["max_tokens"] == 256
    assert req["tools"][0] == {
        "name": "get_order_status",
        "input_schema": TOOL.parameters,
        "description": "Order status",
        "strict": True,
    }
    assert req["tool_choice"] == {"type": "any", "disable_parallel_tool_use": True}
    assert req["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": "low"}
    assert [b["text"] for b in req["messages"][0]["content"]] == ["ctx", "hi"]
    assert AN.validate_request(req) == []
    pytest.importorskip("anthropic")
    import inspect

    from anthropic.resources.messages import Messages

    assert set(req) <= set(inspect.signature(Messages.create).parameters)


def test_anthropic_max_tokens_required_and_conflict() -> None:
    with pytest.raises(ConfigurationError, match="max_tokens"):
        AN.build_request(
            ModelTarget(provider="anthropic", model="m"),
            RequestPolicy(),
            TestCase(id="c", input="x"),
            instructions=None,
        )
    with pytest.raises(ConfigurationError):
        AN.build_request(
            ModelTarget(provider="anthropic", model="m", request_parameters={"max_tokens": 5}),
            RequestPolicy(max_output_tokens=10),
            TestCase(id="c", input="x"),
            instructions=None,
        )
    ok = AN.build_request(
        ModelTarget(provider="anthropic", model="m", request_parameters={"max_tokens": 5}),
        RequestPolicy(),
        TestCase(id="c", input="x"),
        instructions=None,
    )
    assert ok["max_tokens"] == 5
    assert AN.validate_request({"model": "m", "max_tokens": 1, "messages": [], "temperature": 1})


def test_anthropic_conversation_merges_turns() -> None:
    case = TestCase(
        id="c",
        input=[
            ConversationTurn(role="user", content="q"),
            ConversationTurn(role="tool_call", tool_name="a", call_id="t1", arguments={}),
            ConversationTurn(role="tool_call", tool_name="b", call_id="t2", arguments={}),
            ConversationTurn(role="tool_result", call_id="t1", result="r1"),
            ConversationTurn(role="tool_result", call_id="t2", result={"x": 1}, is_error=True),
        ],
    )
    req = AN.build_request(
        ModelTarget(provider="anthropic", model="m"), RequestPolicy(max_output_tokens=10), case, instructions=None
    )
    assert [m["role"] for m in req["messages"]] == ["user", "assistant", "user"]
    assert len(req["messages"][1]["content"]) == 2 and req["messages"][2]["content"][1]["is_error"] is True


def test_anthropic_continuation_sends_assistant_content_unchanged() -> None:
    raw = fixture("anthropic/tool_use.json")
    call = AN.normalize_response(raw, case_id="c", side="target").tool_calls[0]
    nxt = AN.continue_request(
        {"model": "m", "max_tokens": 5, "messages": [{"role": "user", "content": "q"}]}, raw, [(call, "shipped", True)]
    )
    assert nxt["messages"][1] == {"role": "assistant", "content": raw["content"]}
    assert nxt["messages"][2]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "toolu_fixture_1",
        "content": "shipped",
        "is_error": True,
    }


# --------------------------------------------------------------------------------- errors


def _status_error(module: str, cls_name: str, status: int, headers: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    sdk = pytest.importorskip(module)
    http = pytest.importorskip("httpx2")  # both SDKs (openai 3.x, anthropic 2.x) are built on httpx2
    request = http.Request("POST", "https://example.invalid/v1")
    response = http.Response(status, request=request, headers=headers or {})
    return getattr(sdk, cls_name)("synthetic", response=response, body=None)


@pytest.mark.parametrize(
    ("module", "cls", "status", "kind", "retryable"),
    [
        ("openai", "RateLimitError", 429, "rate_limit", True),
        ("openai", "AuthenticationError", 401, "authentication", False),
        ("openai", "BadRequestError", 400, "invalid_request", False),
        ("openai", "InternalServerError", 500, "server", True),
        ("anthropic", "RateLimitError", 429, "rate_limit", True),
        ("anthropic", "NotFoundError", 404, "not_found", False),
        ("anthropic", "PermissionDeniedError", 403, "permission", False),
    ],
)
def test_sdk_errors_are_normalized(module: str, cls: str, status: int, kind: str, retryable: bool) -> None:
    exc = _status_error(module, cls, status, {"retry-after": "7"})
    err = normalize_sdk_error(exc, module)
    assert err.kind == kind and err.retryable == retryable and err.status_code == status
    assert "synthetic" not in str(err)  # provider messages are not propagated
    if kind == "rate_limit":
        assert err.retry_after == 7


def test_timeout_and_connection_errors_by_class_name() -> None:
    class APITimeoutError(Exception):
        pass

    class APIConnectionError(Exception):
        pass

    assert normalize_sdk_error(APITimeoutError(), "openai").kind == "timeout"
    assert normalize_sdk_error(APIConnectionError(), "openai").retryable
    assert normalize_sdk_error(ValueError(), "openai").kind == "unknown"


def test_overloaded_status() -> None:
    class Overloaded(Exception):
        status_code = 529

    err = normalize_sdk_error(Overloaded(), "anthropic")
    assert err.kind == "overloaded" and err.retryable


def test_get_adapter_and_to_plain() -> None:
    assert get_adapter("openai").name == "openai" and get_adapter("anthropic").name == "anthropic"
    with pytest.raises(ConfigurationError):
        get_adapter("other")
    with pytest.raises(ConfigurationError):
        to_plain(object())


def test_sdk_round_trip_with_real_types() -> None:
    openai = pytest.importorskip("openai")
    from openai.types.responses import Response

    obj = Response.model_validate(fixture("openai/function_call.json"))
    plain = to_plain(obj)
    assert OA.normalize_response(plain, case_id="c", side="source").tool_calls[0].tool_name == "get_order_status"
    assert openai


def test_missing_sdk_reports_sdk_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):  # type: ignore[no-untyped-def]
        if name == "openai":
            raise ImportError("no openai")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ProviderError) as info:
        OpenAIResponsesAdapter()._make_client(ModelTarget(provider="openai", model="m"), asynchronous=False)
    assert info.value.kind == "sdk_missing"
