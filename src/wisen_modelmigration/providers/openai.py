"""OpenAI Responses API adapter (``client.responses.create``).

Request rendering:

* ``instructions`` <- request policy instructions; ``input`` <- the test case (a string or a
  list of input items for scripted conversations).
* function tools are rendered flat (``{"type": "function", "name", "parameters", "strict"}``).
* ``text.format`` <- ``{"type": "json_schema", "name", "schema", "strict"}`` when the policy
  has an output schema enforced by the provider.
* ``store`` defaults to ``False`` so evaluation prompts are not retained as stored responses,
  unless ``request_parameters`` sets it.

Response normalization reads ``output`` items: ``message`` items (``output_text`` and
``refusal`` parts), ``function_call`` items (``call_id`` correlation, JSON ``arguments``) and
records other item types by name only. Reasoning items are never stored.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..compatibility.tools import render_openai_tool
from ..exceptions import ProviderError
from ..metrics.usage import normalize_openai_usage
from ..models.configuration import ModelTarget, NamedToolChoice, RequestPolicy
from ..models.datasets import TestCase
from ..models.responses import NormalizedResponse, ProviderErrorInfo, Side, ToolCallRecord
from .base import BaseAdapter, merge_native, parse_json_arguments, parse_structured, serialize_tool_result

_INCOMPLETE_OUTCOME = {"max_output_tokens": "truncated", "content_filter": "refusal"}


def _input_items(case: TestCase) -> str | list[dict[str, Any]]:
    if isinstance(case.input, str):
        if case.context is None:
            return case.input
        return [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": case.context},
                    {"type": "input_text", "text": case.input},
                ],
            }
        ]
    items: list[dict[str, Any]] = []
    last_user = max(i for i, t in enumerate(case.input) if t.role in ("user", "tool_result"))
    for index, turn in enumerate(case.input):
        if turn.role == "user":
            if index == last_user and case.context is not None:
                content: Any = [
                    {"type": "input_text", "text": case.context},
                    {"type": "input_text", "text": turn.content},
                ]
            else:
                content = turn.content
            items.append({"role": "user", "content": content})
        elif turn.role == "assistant":
            items.append({"role": "assistant", "content": turn.content})
        elif turn.role == "tool_call":
            items.append(
                {
                    "type": "function_call",
                    "call_id": turn.call_id,
                    "name": turn.tool_name,
                    "arguments": json.dumps(turn.arguments or {}, ensure_ascii=False, sort_keys=True),
                }
            )
        else:
            items.append(
                {"type": "function_call_output", "call_id": turn.call_id, "output": serialize_tool_result(turn.result)}
            )
    return items


class OpenAIResponsesAdapter(BaseAdapter):
    name = "openai"

    def build_request(
        self, target: ModelTarget, policy: RequestPolicy, case: TestCase, *, instructions: str | None
    ) -> dict[str, Any]:
        request: dict[str, Any] = {"model": target.model, "input": _input_items(case)}
        if instructions:
            request["instructions"] = instructions
        if policy.max_output_tokens is not None:
            request["max_output_tokens"] = policy.max_output_tokens
        if policy.tools:
            request["tools"] = [render_openai_tool(t) for t in policy.tools]
            choice = policy.tool_choice
            request["tool_choice"] = (
                {"type": "function", "name": choice.name} if isinstance(choice, NamedToolChoice) else choice
            )
            if policy.parallel_tool_calls is not None:
                request["parallel_tool_calls"] = policy.parallel_tool_calls
        schema = policy.output_schema
        if schema is not None and schema.enforce_with_provider:
            fmt: dict[str, Any] = {
                "type": "json_schema",
                "name": schema.name,
                "schema": schema.json_schema,
                "strict": schema.strict,
            }
            if schema.description:
                fmt["description"] = schema.description
            request["text"] = {"format": fmt}
        native = dict(target.request_parameters)
        native.setdefault("store", False)
        return merge_native(request, native, self.name)

    def validate_request(self, request: dict[str, Any]) -> list[str]:
        problems = []
        if not request.get("model"):
            problems.append("model is required")
        if "input" not in request:
            problems.append("input is required")
        return problems

    # ------------------------------------------------------------------------ normalization
    def normalize_response(
        self, raw: Mapping[str, Any], *, case_id: str, side: Side, repetition: int = 0, expects_json: bool = False
    ) -> NormalizedResponse:
        status = raw.get("status")
        texts: list[str] = []
        refusals: list[str] = []
        calls: list[ToolCallRecord] = []
        other: list[str] = []
        reasoning_items = 0
        output = raw.get("output")
        if not isinstance(output, list):
            output = []
        for item in output:
            if not isinstance(item, Mapping):
                continue
            kind = item.get("type")
            if kind == "message":
                for part in item.get("content") or []:
                    if not isinstance(part, Mapping):
                        continue
                    if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                        texts.append(part["text"])
                    elif part.get("type") == "refusal" and isinstance(part.get("refusal"), str):
                        refusals.append(part["refusal"])
            elif kind == "function_call":
                arguments, valid = parse_json_arguments(item.get("arguments"))
                calls.append(
                    ToolCallRecord(
                        provider=self.name,
                        tool_name=str(item.get("name") or ""),
                        arguments=arguments,
                        raw_arguments=item.get("arguments") if isinstance(item.get("arguments"), str) else None,
                        arguments_valid_json=valid,
                        call_id=item.get("call_id"),
                        sequence_index=len(calls),
                        status=item.get("status"),
                    )
                )
            elif kind == "reasoning":
                reasoning_items += 1
            elif isinstance(kind, str):
                other.append(kind)
        text = "".join(texts) if texts else None
        incomplete = raw.get("incomplete_details") or {}
        reason = incomplete.get("reason") if isinstance(incomplete, Mapping) else None
        error = raw.get("error")
        err_info: ProviderErrorInfo | None = None
        if status == "failed" or (isinstance(error, Mapping) and error):
            outcome = "provider_error"
            code = error.get("code") if isinstance(error, Mapping) else None
            err_info = ProviderErrorInfo(kind="server", message=f"response failed ({code or 'no code'})")
        elif refusals:
            outcome = "refusal"
        elif status == "incomplete":
            outcome = _INCOMPLETE_OUTCOME.get(str(reason), "incomplete")
        elif status == "completed":
            outcome = "tool_handoff" if calls else "completed"
        elif status in ("cancelled", "in_progress", "queued"):
            outcome = "incomplete"
        else:
            outcome = "unsupported_output"
        structured, parse_error = (None, None)
        if expects_json and outcome not in ("provider_error",):
            structured, parse_error = parse_structured(text)
        usage_raw = raw.get("usage")
        return NormalizedResponse(
            provider=self.name,
            model=str(raw.get("model") or ""),
            case_id=case_id,
            side=side,
            repetition=repetition,
            response_id=raw.get("id"),
            outcome=outcome,
            status=str(status) if status is not None else None,
            finish_reason=str(reason) if reason else status,
            text=text,
            structured=structured,
            structured_parse_error=parse_error,
            refusal="\n".join(refusals) if refusals else None,
            tool_calls=calls,
            usage=normalize_openai_usage(usage_raw) if isinstance(usage_raw, Mapping) else None,
            error=err_info,
            provider_metadata={
                k: v
                for k, v in {
                    "other_output_items": other or None,
                    "reasoning_items": reasoning_items or None,
                    "service_tier": raw.get("service_tier"),
                    "incomplete_reason": reason,
                }.items()
                if v is not None
            },
        )

    def continue_request(
        self, request: dict[str, Any], raw: Mapping[str, Any], results: list[tuple[ToolCallRecord, Any, bool]]
    ) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        current = request.get("input")
        if isinstance(current, str):
            items.append({"role": "user", "content": current})
        elif isinstance(current, list):
            items.extend(current)
        for item in raw.get("output") or []:
            if not isinstance(item, Mapping):
                continue
            if item.get("type") == "function_call":
                items.append(
                    {
                        "type": "function_call",
                        "call_id": item.get("call_id"),
                        "name": item.get("name"),
                        "arguments": item.get("arguments") or "{}",
                    }
                )
            elif item.get("type") == "message":
                text = "".join(
                    p.get("text", "")
                    for p in item.get("content") or []
                    if isinstance(p, Mapping) and p.get("type") == "output_text"
                )
                if text:
                    items.append({"role": "assistant", "content": text})
            elif item.get("type") == "reasoning" and item.get("encrypted_content"):
                items.append(dict(item))
        for call, result, _is_error in results:
            items.append(
                {"type": "function_call_output", "call_id": call.call_id, "output": serialize_tool_result(result)}
            )
        return {**request, "input": items}

    # ---------------------------------------------------------------------------- transport
    def _make_client(self, target: ModelTarget, *, asynchronous: bool) -> Any:
        try:
            import openai
        except ImportError:
            raise ProviderError(
                'the OpenAI SDK is not installed: pip install "wisen-modelmigration[openai]"', kind="sdk_missing"
            ) from None
        cls = openai.AsyncOpenAI if asynchronous else openai.OpenAI
        return cls(max_retries=0, timeout=target.timeout)

    def _call(self, client: Any, request: dict[str, Any]) -> Any:
        return client.responses.create(**request)
