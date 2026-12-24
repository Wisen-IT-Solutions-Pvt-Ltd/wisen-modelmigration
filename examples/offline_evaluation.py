"""Offline evaluation of the example project: no credentials, no network.

python examples/offline_evaluation.py
"""

from pathlib import Path

from wisen_modelmigration import MigrationRunner, assess_migration, load_dataset, load_project
from wisen_modelmigration.reports import render_html, render_json, render_markdown

HERE = Path(__file__).parent
OUT = HERE / "output"

project = load_project(HERE / "data" / "migration.yaml")
dataset = load_dataset(project.dataset_path)

runner = MigrationRunner(project.config, dataset, recordings=project.recordings_path)
report = runner.run(mode="offline")
assessment = assess_migration(report, project.config.evaluation_policy)

OUT.mkdir(exist_ok=True)
(OUT / "results.json").write_text(render_json(report, assessment), encoding="utf-8")
(OUT / "report.md").write_text(render_markdown(report, assessment), encoding="utf-8")
(OUT / "report.html").write_text(render_html(report, assessment), encoding="utf-8")

print(report.summary)
print()
print("Readiness:", assessment.status.value)
for blocker in assessment.blockers:
    print("  blocker:", blocker)
print(f"Reports written to {OUT}")
