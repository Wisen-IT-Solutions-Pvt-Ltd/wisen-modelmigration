"""Real SDK clients over a mocked HTTP transport: the rendered requests are accepted by the official
SDKs, sent to the documented endpoints, and their typed responses normalize correctly. No network."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from helpers import config, dataset, fixture, live_env

from wisen_modelmigration import MigrationRunner, ModelTarget, OutputSchema, RequestPolicy, TestCase, ToolDefinition
from wisen_modelmigration.exceptions import ProviderError
from wisen_modelmigration.providers.anthropic import AnthropicMessagesAdapter
from wisen_modelmigration.providers.openai import OpenAIResponsesAdapter

openai = pytest.importorskip("openai")
anthropic = pytest.importorskip("anthropic")
httpx2 = pytest.importorskip("httpx2")

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}


class Recorder:
    def __init__(self, responses: list[tuple[int, dict[str, Any]]]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        status, body = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return httpx2.Response(status, json=body, headers={"request-id": "req_mock_1", "x-request-id": "req_mock_1"})

    def body(self, i: int = 0) -> dict[str, Any]:
        return json.loads(self.requests[i].content)


def openai_adapter(rec: Recorder, target: ModelTarget) -> OpenAIResponsesAdapter:
    adapter = OpenAIResponsesAdapter()
    transport = httpx2.MockTransport(rec)
    adapter._clients[("sync", target.timeout)] = openai.OpenAI(
        api_key="sk-test", max_retries=0, http_client=openai.DefaultHttpxClient(transport=transport)
    )
    adapter._clients[("async", target.timeout)] = openai.AsyncOpenAI(
        api_key="sk-test", max_retries=0, http_client=openai.DefaultAsyncHttpxClient(transport=transport)
    )
    return adapter


def anthropic_adapter(rec: Recorder, target: ModelTarget) -> AnthropicMessagesAdapter:
    adapter = AnthropicMessagesAdapter()
    transport = httpx2.MockTransport(rec)
    adapter._clients[("sync", target.timeout)] = anthropic.Anthropic(
        api_key="sk-ant-test", max_retries=0, http_client=anthropic.DefaultHttpxClient(transport=transport)
    )
    adapter._clients[("async", target.timeout)] = anthropic.AsyncAnthropic(
        api_key="sk-ant-test", max_retries=0, http_client=anthropic.DefaultAsyncHttpxClient(transport=transport)
    )
    return adapter


def test_openai_sdk_round_trip() -> None:
    target = ModelTarget(provider="openai", model="m1", request_parameters={"reasoning": {"effort": "low"}})
    rec = Recorder([(200, fixture("openai/structured.json"))])
    adapter = openai_adapter(rec, target)
    policy = RequestPolicy(instructions="x", output_schema=OutputSchema(schema=SCHEMA), max_output_tokens=50)
    request = adapter.build_request(target, policy, TestCase(id="c", input="hi"), instructions="x")
    raw = adapter.generate(target, request)
    sent = rec.body()
    assert rec.requests[0].url.path.endswith("/responses")
    assert (
        sent["text"]["format"]["type"] == "json_schema" and sent["store"] is False and sent["max_output_tokens"] == 50
    )
    norm = adapter.normalize_response(raw.body, case_id="c", side="source", expects_json=True)
    assert norm.structured["category"] == "billing" and norm.usage is not None and norm.usage.cache_read_tokens == 256


def test_anthropic_sdk_round_trip_async() -> None:
    target = ModelTarget(provider="anthropic", model="m2")
    rec = Recorder([(200, fixture("anthropic/tool_use.json"))])
    adapter = anthropic_adapter(rec, target)
    tool = ToolDefinition(
        name="get_order_status", parameters={"type": "object", "properties": {"order_id": {"type": "string"}}}
    )
    policy = RequestPolicy(tools=[tool], max_output_tokens=64)
    request = adapter.build_request(target, policy, TestCase(id="c", input="status?"), instructions="Be brief.")
    raw = asyncio.run(adapter.agenerate(target, request))
    sent = rec.body()
    assert rec.requests[0].url.path.endswith("/v1/messages")
    assert sent["system"] == "Be brief." and sent["tools"][0]["input_schema"]["type"] == "object"
    assert "temperature" not in sent
    assert raw.request_id == "req_mock_1"
    norm = adapter.normalize_response(raw.body, case_id="c", side="target")
    assert norm.tool_calls[0].call_id == "toolu_fixture_1"
    asyncio.run(adapter.aclose())


@pytest.mark.parametrize(
    ("status", "kind"),
    [(429, "rate_limit"), (401, "authentication"), (500, "server"), (529, "overloaded"), (400, "invalid_request")],
)
def test_sdk_http_errors_become_provider_errors(status: int, kind: str) -> None:
    target = ModelTarget(provider="anthropic", model="m2")
    body = {"type": "error", "error": {"type": "x", "message": "PROMPT-ECHO secret"}}
    adapter = anthropic_adapter(Recorder([(status, body)]), target)
    request = adapter.build_request(
        target, RequestPolicy(max_output_tokens=5), TestCase(id="c", input="x"), instructions=None
    )
    with pytest.raises(ProviderError) as info:
        adapter.generate(target, request)
    assert info.value.kind == kind and "PROMPT-ECHO" not in str(info.value)


def test_runner_with_real_sdk_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    cfg = config()
    oa = openai_adapter(Recorder([(200, fixture("openai/text_completed.json"))]), cfg.source)
    an = anthropic_adapter(Recorder([(200, fixture("anthropic/text_end_turn.json"))]), cfg.target)
    ds = dataset({"id": "c1", "input": "Classify", "expected_output": "billing", "match": "case_insensitive"})
    report = MigrationRunner(cfg, ds, adapters={"openai": oa, "anthropic": an}).run(
        "live", budget_usd="1", allow_live=True
    )
    assert report.results[0].classification == "both_pass"
    assert report.results[0].target.response.request_id == "req_mock_1"
