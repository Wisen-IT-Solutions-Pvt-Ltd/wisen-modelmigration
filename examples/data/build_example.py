"""Generate the synthetic example project in examples/data (dataset + recorded responses).

All content is invented for demonstration. Model names are placeholders and the pricing
snapshot holds illustrative numbers, not real provider prices.

    python examples/data/build_example.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
SRC_MODEL, TGT_MODEL = "example-openai-model", "example-claude-model"

TICKET_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["billing", "shipping", "account", "other"]},
        "priority": {"type": "string", "enum": ["low", "normal", "high"]},
        "summary": {"type": "string", "maxLength": 200},
    },
    "required": ["category", "priority", "summary"],
    "additionalProperties": False,
}

CASES: list[dict[str, Any]] = [
    {
        "id": "classify-001",
        "input": "Classify this ticket with one word (billing, shipping, account, other): 'I was charged twice for my order.'",
        "expected_output": "billing",
        "match": "case_insensitive",
        "tags": ["classification"],
    },
    {
        "id": "classify-002",
        "input": "Classify this ticket with one word (billing, shipping, account, other): 'My parcel is stuck in transit.'",
        "expected_output": "shipping",
        "match": "case_insensitive",
        "tags": ["classification"],
    },
    {
        "id": "classify-003",
        "input": "Classify this ticket with one word (billing, shipping, account, other): 'I cannot reset my password.'",
        "expected_output": "account",
        "match": "case_insensitive",
        "tags": ["classification"],
        "priority": "critical",
    },
    {
        "id": "summary-001",
        "input": "Summarize for an agent: 'Hi, my order #A-1001 arrived late and the box was damaged. I would like a refund for the delivery fee.'",
        "expected_keywords": ["refund", "delivery"],
        "tags": ["summarization"],
        "assertions": [{"type": "max_length", "chars": 400}],
    },
    {
        "id": "triage-001",
        "input": "Triage this ticket as JSON: 'Double charge on invoice 2041, please fix today.'",
        "expected_schema": TICKET_SCHEMA,
        "tags": ["structured"],
        "priority": "high",
        "assertions": [{"type": "field_equals", "path": "category", "value": "billing"}],
    },
    {
        "id": "triage-002",
        "input": "Triage this ticket as JSON: 'Where is my package? Tracking has not updated for a week.'",
        "expected_schema": TICKET_SCHEMA,
        "tags": ["structured"],
        "assertions": [{"type": "field_equals", "path": "category", "value": "shipping"}],
    },
    {
        "id": "tool-001",
        "input": "What is the status of order demo-123?",
        "expected_tool_calls": [{"name": "get_order_status", "arguments": {"order_id": "demo-123"}}],
        "tool_fixtures": [
            {
                "tool": "get_order_status",
                "arguments": {"order_id": "demo-123"},
                "result": {"status": "shipped", "eta": "tomorrow"},
            }
        ],
        "expected_keywords": ["shipped"],
        "tags": ["tools"],
        "priority": "critical",
    },
    {
        "id": "tool-002",
        "input": "Thanks, that's all I needed!",
        "expect_no_tool_calls": True,
        "tags": ["tools"],
    },
    {
        "id": "memory-001",
        "input": [
            {"role": "user", "content": "My name is Alex and my order number is demo-555."},
            {"role": "assistant", "content": "Thanks Alex, I have noted order demo-555."},
            {"role": "user", "content": "Which order number did I give you? Reply with the number only."},
        ],
        "expected_output": "demo-555",
        "match": "normalized",
        "tags": ["multi-turn"],
    },
]


def oa(
    rid: str,
    output: list[dict[str, Any]],
    inp: int,
    out: int,
    cached: int = 0,
    status: str = "completed",
    incomplete: str | None = None,
) -> dict[str, Any]:
    return {
        "id": rid,
        "object": "response",
        "created_at": 1766400000,
        "model": SRC_MODEL,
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
        "usage": {
            "input_tokens": inp,
            "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": 0},
            "output_tokens": out,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": inp + out,
        },
    }


def oa_text(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "id": "msg_x",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def oa_call(name: str, args: dict[str, Any], call_id: str) -> dict[str, Any]:
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": name,
        "arguments": json.dumps(args),
        "status": "completed",
    }


def an(mid: str, content: list[dict[str, Any]], stop: str, inp: int, out: int, cache_read: int = 0) -> dict[str, Any]:
    return {
        "id": mid,
        "type": "message",
        "role": "assistant",
        "model": TGT_MODEL,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {
            "input_tokens": inp,
            "output_tokens": out,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": cache_read,
        },
    }


def an_text(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def entry(
    case_id: str,
    side: str,
    provider: str,
    latency: float,
    rounds: list[dict[str, Any]] | None = None,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    e: dict[str, Any] = {
        "case_id": case_id,
        "side": side,
        "repetition": 0,
        "provider": provider,
        "model": SRC_MODEL if side == "source" else TGT_MODEL,
        "latency_ms": latency,
        "attempts": 1,
    }
    if rounds is not None:
        e["rounds"] = rounds
    if error is not None:
        e["error"] = error
    return e


def recordings() -> dict[str, Any]:
    j = json.dumps
    entries = [
        # classification
        entry("classify-001", "source", "openai", 610, [oa("r1", [oa_text("billing")], 95, 2)]),
        entry("classify-001", "target", "anthropic", 720, [an("m1", [an_text("Billing")], "end_turn", 101, 3)]),
        entry("classify-002", "source", "openai", 590, [oa("r2", [oa_text("shipping")], 95, 2)]),
        entry("classify-002", "target", "anthropic", 705, [an("m2", [an_text("Shipping.")], "end_turn", 101, 3)]),
        entry("classify-003", "source", "openai", 640, [oa("r3", [oa_text("account")], 94, 2)]),
        entry("classify-003", "target", "anthropic", 690, [an("m3", [an_text("account")], "end_turn", 100, 2)]),
        # summarization
        entry(
            "summary-001",
            "source",
            "openai",
            1450,
            [
                oa(
                    "r4",
                    [
                        oa_text(
                            "Customer reports late delivery of order #A-1001 with a damaged box and requests a refund of the delivery fee."
                        )
                    ],
                    140,
                    31,
                )
            ],
        ),
        entry(
            "summary-001",
            "target",
            "anthropic",
            1610,
            [
                an(
                    "m4",
                    [an_text("Order #A-1001 arrived late and damaged; customer wants the delivery fee refunded.")],
                    "end_turn",
                    150,
                    24,
                )
            ],
        ),
        # structured
        entry(
            "triage-001",
            "source",
            "openai",
            980,
            [
                oa(
                    "r5",
                    [
                        oa_text(
                            j({"category": "billing", "priority": "high", "summary": "Double charge on invoice 2041."})
                        )
                    ],
                    260,
                    28,
                    cached=0,
                )
            ],
        ),
        entry(
            "triage-001",
            "target",
            "anthropic",
            1040,
            [
                an(
                    "m5",
                    [an_text(j({"category": "billing", "priority": "high", "summary": "Invoice 2041 charged twice."}))],
                    "end_turn",
                    280,
                    26,
                )
            ],
        ),
        entry(
            "triage-002",
            "source",
            "openai",
            1010,
            [
                oa(
                    "r6",
                    [
                        oa_text(
                            j(
                                {
                                    "category": "shipping",
                                    "priority": "normal",
                                    "summary": "Tracking not updated for a week.",
                                }
                            )
                        )
                    ],
                    262,
                    27,
                )
            ],
        ),
        entry(
            "triage-002",
            "target",
            "anthropic",
            1120,
            [
                an(
                    "m6",
                    [
                        an_text(
                            j({"category": "shipping", "priority": "urgent", "summary": "Package tracking stalled."})
                        )
                    ],
                    "end_turn",
                    281,
                    25,
                )
            ],
        ),
        # tools: two rounds each (call, then answer using the fixture result)
        entry(
            "tool-001",
            "source",
            "openai",
            1900,
            [
                oa("r7", [oa_call("get_order_status", {"order_id": "demo-123"}, "call_7")], 210, 19),
                oa("r7b", [oa_text("Order demo-123 has shipped and should arrive tomorrow.")], 260, 14),
            ],
        ),
        entry(
            "tool-001",
            "target",
            "anthropic",
            2150,
            [
                an(
                    "m7",
                    [
                        an_text("Let me check."),
                        {
                            "type": "tool_use",
                            "id": "toolu_7",
                            "name": "get_order_status",
                            "input": {"order_id": "demo-123"},
                        },
                    ],
                    "tool_use",
                    330,
                    40,
                ),
                an(
                    "m7b", [an_text("Good news: order demo-123 has shipped and arrives tomorrow.")], "end_turn", 400, 18
                ),
            ],
        ),
        entry("tool-002", "source", "openai", 520, [oa("r8", [oa_text("You're welcome! Have a great day.")], 180, 9)]),
        entry("tool-002", "target", "anthropic", 560, [an("m8", [an_text("Happy to help!")], "end_turn", 300, 6)]),
        # multi-turn
        entry("memory-001", "source", "openai", 700, [oa("r9", [oa_text("demo-555")], 150, 4)]),
        entry(
            "memory-001",
            "target",
            "anthropic",
            3000,
            error={"kind": "overloaded", "status_code": 529, "message": "recorded overloaded error", "retryable": True},
        ),
    ]
    return {
        "format": "wisen-modelmigration.recordings",
        "version": 1,
        "description": "Synthetic example recordings",
        "entries": entries,
    }


def main() -> None:
    dataset = {
        "name": "support-regression",
        "version": "1",
        "description": "Synthetic customer-support cases",
        "cases": CASES,
    }
    (HERE / "support_dataset.json").write_text(json.dumps(dataset, indent=2) + "\n", encoding="utf-8")
    (HERE / "support_recordings.json").write_text(json.dumps(recordings(), indent=2) + "\n", encoding="utf-8")
    print("wrote support_dataset.json and support_recordings.json")


if __name__ == "__main__":
    main()
