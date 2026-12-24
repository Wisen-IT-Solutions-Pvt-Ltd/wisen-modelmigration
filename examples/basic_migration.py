"""The smallest useful migration check, defined entirely in Python.

python examples/basic_migration.py
"""

from wisen_modelmigration import (
    MigrationConfig,
    MigrationDataset,
    MigrationPolicy,
    MigrationRunner,
    ModelTarget,
    RequestPolicy,
    TestCase,
    assess_migration,
    check_compatibility,
)
from wisen_modelmigration.providers.recorded import RecordingSet

config = MigrationConfig(
    name="customer-support-migration",
    source=ModelTarget(provider="openai", model="configured-openai-model"),
    target=ModelTarget(provider="anthropic", model="configured-claude-model"),
    request_policy=RequestPolicy(instructions="Answer with one word.", max_output_tokens=50),
)

dataset = MigrationDataset(
    name="support-regression",
    cases=[
        TestCase(
            id="case-001", input="Classify: 'I was charged twice.'", expected_output="billing", match="case_insensitive"
        ),
        TestCase(
            id="case-002", input="Classify: 'My parcel is late.'", expected_output="shipping", match="case_insensitive"
        ),
    ],
)


def openai_text(text: str) -> dict:
    return {
        "id": "resp_demo",
        "status": "completed",
        "model": "configured-openai-model",
        "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}],
        "usage": {"input_tokens": 40, "output_tokens": 2, "total_tokens": 42},
    }


def claude_text(text: str) -> dict:
    return {
        "id": "msg_demo",
        "type": "message",
        "role": "assistant",
        "model": "configured-claude-model",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 45, "output_tokens": 2},
    }


# Responses you recorded earlier (synthetic here). Live mode would request them instead.
recordings = RecordingSet.model_validate(
    {
        "entries": [
            {"case_id": "case-001", "side": "source", "provider": "openai", "response": openai_text("billing")},
            {"case_id": "case-001", "side": "target", "provider": "anthropic", "response": claude_text("Billing")},
            {"case_id": "case-002", "side": "source", "provider": "openai", "response": openai_text("shipping")},
            {"case_id": "case-002", "side": "target", "provider": "anthropic", "response": claude_text("Shipping.")},
        ]
    }
)

print(check_compatibility(config=config).render_text())
report = MigrationRunner(config, dataset, recordings=recordings).run(mode="offline")
print(report.summary)
assessment = assess_migration(report, MigrationPolicy(minimum_pass_rate=0.95))
print("Readiness:", assessment.status.value, assessment.blockers)
