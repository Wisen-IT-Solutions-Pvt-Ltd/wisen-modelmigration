"""Starter files for ``wisen-migrate init``."""

from __future__ import annotations

from pathlib import Path

MIGRATION = """\
# Migration project. Replace the placeholder model IDs with the models you use.
# Credentials come from the environment (OPENAI_API_KEY / ANTHROPIC_API_KEY), never from this file.
name: my-model-migration
source:
  provider: openai
  model: REPLACE-WITH-CURRENT-MODEL
target:
  provider: anthropic
  model: REPLACE-WITH-CANDIDATE-MODEL
request_policy:
  instructions: You are a helpful assistant for ACME support. Answer briefly.
  max_output_tokens: 512
dataset: dataset.jsonl
# recordings: recordings.json   # recorded responses for offline evaluation
pricing: pricing.yaml
policy: policy.yaml
"""

DATASET = """\
{"dataset": {"name": "starter", "version": "1"}}
{"id": "case-001", "input": "Classify this ticket with one word (billing, shipping, other): 'I was charged twice.'", "expected_output": "billing", "match": "case_insensitive", "tags": ["classification"]}
{"id": "case-002", "input": "Summarize: 'My parcel arrived late and I want a refund of the delivery fee.'", "expected_keywords": ["refund", "delivery"], "tags": ["summarization"]}
"""

POLICY = """\
# Your acceptance criteria (illustrative values; choose your own).
name: release-gate
version: "1"
minimum_pass_rate: 0.95
maximum_pass_rate_drop: 2
maximum_error_rate: 0.02
maximum_latency_regression_percent: 20
maximum_cost_increase_percent: 15
require_all_critical_tests: true
"""

PRICING = """\
# Fill in current rates from the providers' pricing pages and note the source and date.
id: my-pricing
version: "1"
currency: USD
effective_date: null
source: null
verified: false
models:
  "openai:REPLACE-WITH-CURRENT-MODEL":
    input_per_million: null
    cached_input_per_million: null
    output_per_million: null
  "anthropic:REPLACE-WITH-CANDIDATE-MODEL":
    input_per_million: null
    cached_input_per_million: null
    cache_write_per_million: null
    output_per_million: null
"""

FILES = {"migration.yaml": MIGRATION, "dataset.jsonl": DATASET, "policy.yaml": POLICY, "pricing.yaml": PRICING}


def write_starter(directory: Path) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in FILES.items():
        path = directory / name
        if path.exists():
            continue
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written
