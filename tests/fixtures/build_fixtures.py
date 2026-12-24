"""Build the sanitized provider fixtures in tests/fixtures/{openai,anthropic}.

Every fixture is validated against the official SDK response types (``openai.types.responses.
Response`` and ``anthropic.types.Message``) when the SDKs are installed, so the fixtures have
the shapes the real APIs return. Content is synthetic; no real customer data.

    python tests/fixtures/build_fixtures.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
MODEL_OA = "fixture-openai-model"
MODEL_AN = "fixture-claude-model"


def oa_usage(inp: int, out: int, cached: int = 0, write: int = 0, reasoning: int = 0) -> dict[str, Any]:
    return {
        "input_tokens": inp,
        "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": write},
        "output_tokens": out,
        "output_tokens_details": {"reasoning_tokens": reasoning},
        "total_tokens": inp + out,
    }


def oa_response(
    rid: str,
    output: list[dict[str, Any]],
    *,
    status: str = "completed",
    usage: dict[str, Any] | None = None,
    incomplete: str | None = None,
) -> dict[str, Any]:
    return {
        "id": rid,
        "object": "response",
        "created_at": 1766400000,
        "model": MODEL_OA,
        "status": status,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "error": None,
        "incomplete_details": {"reason": incomplete} if incomplete else None,
        "instructions": None,
        "metadata": {},
        "temperature": None,
        "top_p": None,
        "usage": usage or oa_usage(120, 18),
    }


def oa_message(text: str, mid: str = "msg_fixture_1") -> dict[str, Any]:
    return {
        "type": "message",
        "id": mid,
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def oa_call(name: str, args: dict[str, Any] | str, call_id: str = "call_fixture_1") -> dict[str, Any]:
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": name,
        "arguments": args if isinstance(args, str) else json.dumps(args),
        "status": "completed",
    }


def an_message(
    mid: str, content: list[dict[str, Any]], stop: str, usage: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": mid,
        "type": "message",
        "role": "assistant",
        "model": MODEL_AN,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": usage
        or {"input_tokens": 140, "output_tokens": 22, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
    }


FIXTURES: dict[str, dict[str, Any]] = {
    "openai/text_completed.json": oa_response("resp_text", [oa_message("billing")]),
    "openai/function_call.json": oa_response(
        "resp_call", [oa_call("get_order_status", {"order_id": "demo-123"})], usage=oa_usage(210, 31)
    ),
    "openai/structured.json": oa_response(
        "resp_struct",
        [
            oa_message(
                json.dumps(
                    {"category": "billing", "priority": "high", "summary": "Refund request for a late delivery."}
                )
            )
        ],
        usage=oa_usage(400, 40, cached=256, write=0, reasoning=12),
    ),
    "openai/refusal.json": oa_response(
        "resp_refusal",
        [
            {
                "type": "message",
                "id": "msg_ref",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "refusal", "refusal": "I can't help with that."}],
            }
        ],
    ),
    "openai/incomplete.json": oa_response(
        "resp_incomplete",
        [oa_message('{"category": "bill')],
        status="incomplete",
        incomplete="max_output_tokens",
        usage=oa_usage(120, 64),
    ),
    "openai/bad_arguments.json": oa_response("resp_badargs", [oa_call("get_order_status", '{"order_id": "demo-1')]),
    "openai/reasoning_then_text.json": oa_response(
        "resp_reason",
        [{"type": "reasoning", "id": "rs_1", "summary": []}, oa_message("The order shipped yesterday.")],
        usage=oa_usage(300, 120, reasoning=90),
    ),
    "anthropic/text_end_turn.json": an_message(
        "msg_text", [{"type": "text", "text": "Billing", "citations": None}], "end_turn"
    ),
    "anthropic/tool_use.json": an_message(
        "msg_tool",
        [
            {"type": "text", "text": "Let me look that up.", "citations": None},
            {
                "type": "tool_use",
                "id": "toolu_fixture_1",
                "name": "get_order_status",
                "input": {"order_id": "demo-123"},
            },
        ],
        "tool_use",
    ),
    "anthropic/structured.json": an_message(
        "msg_struct",
        [
            {
                "type": "text",
                "text": json.dumps({"category": "billing", "priority": "urgent", "summary": "Refund request."}),
                "citations": None,
            }
        ],
        "end_turn",
        usage={
            "input_tokens": 50,
            "output_tokens": 30,
            "cache_creation_input_tokens": 300,
            "cache_read_input_tokens": 1000,
        },
    ),
    "anthropic/max_tokens.json": an_message(
        "msg_trunc", [{"type": "text", "text": '{"category": "bil', "citations": None}], "max_tokens"
    ),
    "anthropic/refusal.json": {
        **an_message("msg_refusal", [], "refusal"),
        "stop_details": {"type": "refusal", "category": "cyber", "explanation": None},
    },
    "anthropic/thinking_then_text.json": an_message(
        "msg_think",
        [
            {"type": "thinking", "thinking": "", "signature": "sig-fixture"},
            {"type": "text", "text": "The order shipped yesterday.", "citations": None},
        ],
        "end_turn",
        usage={
            "input_tokens": 200,
            "output_tokens": 150,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens_details": {"thinking_tokens": 110},
        },
    ),
}


def validate(name: str, data: dict[str, Any]) -> None:
    try:
        if name.startswith("openai/"):
            from openai.types.responses import Response

            Response.model_validate(data)
        else:
            from anthropic.types import Message

            Message.model_validate(data)
    except ImportError:
        print(f"  (SDK not installed; {name} not validated)")


def main() -> None:
    for name, data in FIXTURES.items():
        validate(name, data)
        path = HERE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print("wrote", path.relative_to(HERE))


if __name__ == "__main__":
    main()
