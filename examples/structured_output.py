"""Structured-output conformance: parse, validate and check business rules separately.

python examples/structured_output.py
"""

import json

from wisen_modelmigration import evaluate_schema

schema = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["billing", "shipping", "account", "other"]},
        "priority": {"type": "string", "enum": ["low", "normal", "high"]},
        "summary": {"type": "string", "maxLength": 200},
    },
    "required": ["category", "priority", "summary"],
    "additionalProperties": False,
}

outputs = {
    "source": json.dumps({"category": "billing", "priority": "high", "summary": "Double charge."}),
    "target": json.dumps({"category": "billing", "priority": "urgent", "summary": "Double charge."}),
    "truncated": '{"category": "bil',
}
for name, text in outputs.items():
    result = evaluate_schema(text, schema)
    print(f"{name:9} parsed={result.parsed!s:5} valid={result.valid!s:5} errors={result.errors[:1]}")
