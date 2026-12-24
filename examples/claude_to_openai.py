"""Claude -> OpenAI: the same application requirements analysed in the other direction.

python examples/claude_to_openai.py
"""

from wisen_modelmigration import (
    CapabilityProfile,
    ModelTarget,
    OutputSchema,
    RequestPolicy,
    check_compatibility,
)

policy = RequestPolicy(
    instructions="Extract the ticket fields.",
    max_output_tokens=400,
    output_schema=OutputSchema(
        schema={
            "type": "object",
            "properties": {"category": {"type": "string"}, "note": {"type": "string", "maxLength": 200}},
            "required": ["category"],
            "additionalProperties": False,
        }
    ),
)
source = ModelTarget(
    provider="anthropic",
    model="configured-claude-model",
    request_parameters={"stop_sequences": ["</ticket>"], "thinking": {"type": "adaptive"}},
)
target = ModelTarget(
    provider="openai",
    model="configured-openai-model",
    capabilities=CapabilityProfile(supports_structured_output=True),
)
report = check_compatibility(source, target, request_policy=policy)
print(report.render_text())
print()
print("Recommendations:")
for item in report.recommendations:
    print(" -", item)
