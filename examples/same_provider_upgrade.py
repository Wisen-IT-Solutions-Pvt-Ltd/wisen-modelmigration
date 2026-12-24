"""Same-provider upgrade (Claude model A -> Claude model B) with a persistent local store.

python examples/same_provider_upgrade.py
"""

import tempfile
from pathlib import Path

from wisen_modelmigration import (
    MigrationClient,
    MigrationDataset,
    MigrationPolicy,
    ModelTarget,
    RequestPolicy,
    TestCase,
)
from wisen_modelmigration.providers.recorded import RecordingSet


def claude(text: str, model: str) -> dict:
    return {
        "id": "msg",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "usage": {
            "input_tokens": 30,
            "output_tokens": 3,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    }


dataset = MigrationDataset(
    name="upgrade-smoke",
    cases=[
        TestCase(id=f"q{i}", input=f"What is {i} + {i}? Reply with the number.", expected_output=str(2 * i))
        for i in range(1, 4)
    ],
)
recordings = RecordingSet.model_validate(
    {
        "entries": [
            entry
            for case in dataset.cases
            for entry in (
                {
                    "case_id": case.id,
                    "side": "source",
                    "provider": "anthropic",
                    "response": claude(case.expected_output, "claude-a"),
                },
                {
                    "case_id": case.id,
                    "side": "target",
                    "provider": "anthropic",
                    "response": claude(case.expected_output, "claude-b"),
                },
            )
        ]
    }
)

with tempfile.TemporaryDirectory() as tmp:
    url = f"sqlite:///{(Path(tmp) / 'migration.db').as_posix()}"
    with MigrationClient(project="assistant", storage=url) as client:
        migration = client.create_migration(
            "claude-a-to-claude-b",
            source=ModelTarget(provider="anthropic", model="claude-a"),
            target=ModelTarget(provider="anthropic", model="claude-b"),
            request_policy=RequestPolicy(max_output_tokens=20),
        )
        report = migration.evaluate(dataset, recordings=recordings)
        assessment = migration.assess(report, MigrationPolicy(minimum_pass_rate=1.0))
        print(report.summary)
        print("Readiness:", assessment.status.value)
        print("Stored runs:", [r.run_id for r in client.list_runs()])
