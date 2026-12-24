"""Anthropic Messages API adapter (``client.messages.create``).

Request rendering:

* ``system`` <- request policy instructions; ``messages`` <- the test case. Scripted tool turns
  become ``tool_use`` blocks in assistant messages and ``tool_result`` blocks in user messages.
* ``max_tokens`` (required by the API) <- ``request_policy.max_output_tokens`` or
  ``request_parameters.max_tokens``.
* tools are rendered with ``input_schema``; ``tool_choice`` maps ``auto``/``none``/``required``/
  a named tool to ``{"type": "auto"|"none"|"any"|"tool"}``; ``parallel_tool_calls=false`` maps to
  ``disable_parallel_tool_use``.
* ``output_config.format`` <- ``{"type": "json_schema", "schema": ...}`` for a provider-enforced
  output schema.

Response normalization reads ``content`` blocks (``text``, ``tool_use``) and ``stop_reason``.
Thinking blocks are counted, never stored. Unknown block types are recorded by name only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..compatibility.tools import render_anthropic_tool
from ..exceptions import ConfigurationError, ProviderError
from ..metrics.usage import normalize_anthropic_usage
from ..models.configuration import ModelTarget, NamedToolChoice, RequestPolicy
from ..models.datasets import TestCase
from ..models.responses import NormalizedResponse, Side, ToolCallRecord
from .base import BaseAdapter, merge_native, parse_structured, serialize_tool_result

STOP_REASON_OUTCOME = {
    "end_turn": "completed",
    "stop_sequence": "completed",
    "max_tokens": "truncated",
    "model_context_window_exceeded": "truncated",
    "tool_use": "tool_handoff",
    "refusal": "refusal",
    "pause_turn": "incomplete",
    "schema_enforcement_failed": "incomplete",
}


def _append(messages: list[dict[str, Any]], role: str, blocks: list[dict[str, Any]]) -> None:
    if messages and messages[-1]["role"] == role and isinstance(messages[-1]["content"], list):
        messages[-1]["content"].extend(blocks)
    else:
        messages.append({"role": role, "content": list(blocks)})


def _messages(case: TestCase) -> list[dict[str, Any]]:
    if isinstance(case.input, str):
        blocks: list[dict[str, Any]] = [{"type": "text", "text": case.input}]
        if case.context is not None:
            blocks.insert(0, {"type": "text", "text": case.context})
        return [{"role": "user", "content": blocks}]
    messages: list[dict[str, Any]] = []
    last_user = max(i for i, t in enumerate(case.input) if t.role in ("user", "tool_result"))
    for index, turn in enumerate(case.input):
        if turn.role == "user":
            blocks = [{"type": "text", "text": turn.content}]
            if index == last_user and case.context is not None:
                blocks.insert(0, {"type": "text", "text": case.context})
            _append(messages, "user", blocks)
        elif turn.role == "assistant":
            _append(messages, "assistant", [{"type": "text", "text": turn.content}])
        elif turn.role == "tool_call":
            _append(
                messages,
                "assistant",
                [{"type": "tool_use", "id": turn.call_id, "name": turn.tool_name, "input": turn.arguments or {}}],
            )
        else:
            block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": turn.call_id,
                "content": serialize_tool_result(turn.result),
            }
            if turn.is_error:
                block["is_error"] = True
            _append(messages, "user", [block])
    return messages


class AnthropicMessagesAdapter(BaseAdapter):
    name = "anthropic"

    def build_request(
        self, target: ModelTarget, policy: RequestPolicy, case: TestCase, *, instructions: str | None
    ) -> dict[str, Any]:
        native = dict(target.request_parameters)
        max_tokens = policy.max_output_tokens
        if "max_tokens" in native:
            if max_tokens is not None and native["max_tokens"] != max_tokens:
                raise ConfigurationError(
                    "anthropic request_parameters.max_tokens conflicts with request_policy.max_output_tokens"
                )
            max_tokens = native.pop("max_tokens")
        if max_tokens is None:
            raise ConfigurationError(
                "the Anthropic Messages API requires max_tokens (request_policy.max_output_tokens)"
            )
        request: dict[str, Any] = {"model": target.model, "max_tokens": max_tokens, "messages": _messages(case)}
        if instructions:
            request["system"] = instructions
        if policy.tools:
            request["tools"] = [render_anthropic_tool(t) for t in policy.tools]
            choice = policy.tool_choice
            if isinstance(choice, NamedToolChoice):
                rendered: dict[str, Any] = {"type": "tool", "name": choice.name}
            else:
                rendered = {"type": {"auto": "auto", "none": "none", "required": "any"}[choice]}
            if policy.parallel_tool_calls is False and rendered["type"] != "none":
                rendered["disable_parallel_tool_use"] = True
            request["tool_choice"] = rendered
        schema = policy.output_schema
        if schema is not None and schema.enforce_with_provider:
            request["output_config"] = {"format": {"type": "json_schema", "schema": schema.json_schema}}
        return merge_native(request, native, self.name)

    def validate_request(self, request: dict[str, Any]) -> list[str]:
        problems = []
        for key in ("model", "max_tokens", "messages"):
            if key not in request:
                problems.append(f"{key} is required")
        messages = request.get("messages") or []
        if messages and messages[0].get("role") != "user":
            problems.append("the first message must have role 'user'")
        for key in ("temperature", "top_p", "top_k"):
            if key in request:
                problems.append(f"{key} is not accepted by the current Messages API")
        return problems

    def normalize_response(
        self, raw: Mapping[str, Any], *, case_id: str, side: Side, repetition: int = 0, expects_json: bool = False
    ) -> NormalizedResponse:
        texts: list[str] = []
        calls: list[ToolCallRecord] = []
        other: list[str] = []
        thinking_blocks = 0
        content = raw.get("content")
        if not isinstance(content, list):
            content = []
        for block in content:
            if not isinstance(block, Mapping):
                continue
            kind = block.get("type")
            if kind == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
            elif kind == "tool_use":
                arguments = block.get("input")
                valid = isinstance(arguments, dict)
                calls.append(
                    ToolCallRecord(
                        provider=self.name,
                        tool_name=str(block.get("name") or ""),
                        arguments=arguments if valid else None,
                        raw_arguments=None if valid else json.dumps(arguments, default=str),
                        arguments_valid_json=valid,
                        call_id=block.get("id"),
                        sequence_index=len(calls),
                    )
                )
            elif kind in ("thinking", "redacted_thinking"):
                thinking_blocks += 1
            elif isinstance(kind, str):
                other.append(kind)
        stop_reason = raw.get("stop_reason")
        outcome = (
            STOP_REASON_OUTCOME.get(str(stop_reason), "unsupported_output") if stop_reason else "unsupported_output"
        )
        text = "".join(texts) if texts else None
        structured, parse_error = (None, None)
        if expects_json:
            structured, parse_error = parse_structured(text)
        stop_details = raw.get("stop_details")
        usage_raw = raw.get("usage")
        return NormalizedResponse(
            provider=self.name,
            model=str(raw.get("model") or ""),
            case_id=case_id,
            side=side,
            repetition=repetition,
            response_id=raw.get("id"),
            outcome=outcome,
            status=str(stop_reason) if stop_reason else None,
            finish_reason=str(stop_reason) if stop_reason else None,
            text=text,
            structured=structured,
            structured_parse_error=parse_error,
            refusal=(
                "refused"
                + (
                    f" ({stop_details.get('category')})"
                    if isinstance(stop_details, Mapping) and stop_details.get("category")
                    else ""
                )
            )
            if stop_reason == "refusal"
            else None,
            tool_calls=calls,
            usage=normalize_anthropic_usage(usage_raw) if isinstance(usage_raw, Mapping) else None,
            provider_metadata={
                k: v
                for k, v in {
                    "other_content_blocks": other or None,
                    "thinking_blocks": thinking_blocks or None,
                    "stop_sequence": raw.get("stop_sequence"),
                    "refusal_category": stop_details.get("category") if isinstance(stop_details, Mapping) else None,
                    "service_tier": (usage_raw or {}).get("service_tier") if isinstance(usage_raw, Mapping) else None,
                }.items()
                if v is not None
            },
        )

    def continue_request(
        self, request: dict[str, Any], raw: Mapping[str, Any], results: list[tuple[ToolCallRecord, Any, bool]]
    ) -> dict[str, Any]:
        messages = [dict(m) for m in request.get("messages") or []]
        # The assistant turn is sent back unchanged (thinking blocks included, as the API requires).
        messages.append({"role": "assistant", "content": list(raw.get("content") or [])})
        blocks = []
        for call, result, is_error in results:
            block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": call.call_id,
                "content": serialize_tool_result(result),
            }
            if is_error:
                block["is_error"] = True
            blocks.append(block)
        messages.append({"role": "user", "content": blocks})
        return {**request, "messages": messages}

    def _make_client(self, target: ModelTarget, *, asynchronous: bool) -> Any:
        try:
            import anthropic
        except ImportError:
            raise ProviderError(
                'the Anthropic SDK is not installed: pip install "wisen-modelmigration[anthropic]"', kind="sdk_missing"
            ) from None
        cls = anthropic.AsyncAnthropic if asynchronous else anthropic.Anthropic
        return cls(max_retries=0, timeout=target.timeout)

    def _call(self, client: Any, request: dict[str, Any]) -> Any:
        return client.messages.create(**request)
