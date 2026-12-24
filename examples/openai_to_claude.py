"""OpenAI -> Claude: compatibility analysis, then (only with --live) a budgeted live evaluation.

python examples/openai_to_claude.py            # offline: compatibility + recorded responses
python examples/openai_to_claude.py --live     # paid: needs OPENAI_API_KEY, ANTHROPIC_API_KEY,
                                               # real model IDs and real prices in the example files
"""

import sys
from pathlib import Path

from wisen_modelmigration import MigrationRunner, assess_migration, check_compatibility, load_dataset, load_project

HERE = Path(__file__).parent
project = load_project(HERE / "data" / "migration.yaml")
dataset = load_dataset(project.dataset_path)

compat = check_compatibility(config=project.config)
print(compat.render_text())

runner = MigrationRunner(project.config, dataset, recordings=project.recordings_path)
if "--live" in sys.argv:
    # Explicit authorization, a spending ceiling and a request ceiling are all required.
    report = runner.run(mode="live", allow_live=True, budget_usd="1.00", max_requests=60)
    runner.recordings_set().save(HERE / "output" / "live-recordings.json")
else:
    report = runner.run(mode="offline")

print(report.summary)
print("Readiness:", assess_migration(report, project.config.evaluation_policy).status.value)
