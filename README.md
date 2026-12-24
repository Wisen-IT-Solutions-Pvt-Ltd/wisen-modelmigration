# wisen-modelmigration

**Test your model migration before your users do.**

wisen-modelmigration helps you decide, with evidence, whether an application can move from one
AI model configuration to another: OpenAI to Claude, Claude to OpenAI, or one model version to
the next on the same provider. It checks which parts of your request configuration carry over,
runs the same test cases against the source and the target, judges every response with explicit
deterministic assertions, compares structured output, tool calls, latency, token usage and
estimated cost, and turns the results into a readiness decision against acceptance criteria you
define.

[Documentation](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/) ·
[Source code](https://github.com/Wisen-IT-Solutions-Pvt-Ltd/wisen-modelmigration) ·
[Changelog](https://github.com/Wisen-IT-Solutions-Pvt-Ltd/wisen-modelmigration/blob/main/CHANGELOG.md)

```bash
pip install wisen-modelmigration
```

An excerpt of the summary the bundled example prints (`wisen-migrate evaluate examples/data/migration.yaml`):

```text
Migration: support-assistant-openai-to-claude (openai:example-openai-model -> anthropic:example-claude-model)
Mode: offline   Status: completed
Dataset: support-regression@1 (9 cases x 1 repetition(s))
Paired results: 9 (8 with verdicts on both sides)

Pass rate:          source 100.0% (9/9)   target 75.0% (6/8)
Structured output:  source 100.0% (n=2)   target 50.0% (n=2)
Tool conformance:   source 100.0% (n=2)   target 100.0% (n=2)
Provider errors:    source 0   target 1   (skipped: 0 / 0)
Median latency:     source 700 ms   target 880 ms   (n=9/8)
Estimated cost:     source 0.004596 USD   target 0.006578 USD   (+43.1%)
Regressed cases (2): classify-002, triage-002
Compatibility: REQUIRES_ADAPTATION (2 finding(s))

Readiness: BLOCKED
  blocker: target pass rate 75.0% < required 90.0%
  blocker: pass rate changed by -25.0 points (allowed drop 5.0 points)
  blocker: target schema conformance 50.0% < required 95.0%
  blocker: target provider error rate 11.1% > allowed 5.0%
  blocker: estimated cost changed by +43.1% (allowed +20.0%)
Note: Pass-rate comparison is statistically weak: fewer than 10 paired verdicts; no significance test was run.
```

The example data is synthetic and its prices are illustrative, but every number above is
computed from the recorded responses; nothing in a report is filled in by hand.

## Contents

1. [Why migrations need testing](#why-migrations-need-testing)
2. [Features](#features)
3. [Architecture](#architecture)
4. [Installation](#installation)
5. [Offline quick start](#offline-quick-start)
6. [Live evaluation](#live-evaluation)
7. [OpenAI to Claude](#openai-to-claude)
8. [Claude to OpenAI](#claude-to-openai)
9. [Same-provider upgrades](#same-provider-upgrades)
10. [Datasets](#datasets)
11. [Request compatibility analysis](#request-compatibility-analysis)
12. [Structured-output testing](#structured-output-testing)
13. [Tool-call evaluation](#tool-call-evaluation)
14. [Latency, tokens and cost](#latency-tokens-and-cost)
15. [Regression analysis](#regression-analysis)
16. [Readiness policies](#readiness-policies)
17. [CI integration](#ci-integration)
18. [Dashboard and REST API](#dashboard-and-rest-api)
19. [Security and privacy](#security-and-privacy)
20. [Deployment](#deployment)
21. [Limitations](#limitations)
22. [Contributing](#contributing)
23. [Who uses it](#who-uses-it)

## Why migrations need testing

Changing a model name is rarely enough. Providers differ in how they take instructions, which
request parameters they accept, how they enforce JSON Schemas, how tools are declared and
called, how conversation state is kept, how prompt caching works, how tokens are counted and
billed, and how they refuse or truncate. A model that does well on one prompt can fail on the
scenario your users care about.

wisen-modelmigration does not promise that two models give identical answers. It gives you
measured evidence: which requirements carry over, which cases regress, how reliable structured
output and tool calls are on each side, and what that costs, under conditions recorded so the
run can be reproduced.

Tools such as [Promptfoo](https://www.promptfoo.dev/), [DeepEval](https://github.com/confident-ai/deepeval)
and [Langfuse](https://langfuse.com/) already evaluate prompts and models, and they do it well.
This package focuses on the migration decision itself: a provider-aware compatibility analysis,
strictly paired source/target evidence, separate accounting of provider, evaluator and
infrastructure failures, and a policy gate with CI exit codes.

## Features

- **Compatibility analysis** of both configurations against the OpenAI Responses API and the
  Anthropic Messages API, with explicit findings (`COMPATIBLE`, `REQUIRES_ADAPTATION`,
  `INCOMPATIBLE`, `UNKNOWN`) and recommendations. Nothing is translated silently.
- **Paired evaluation**: every case runs on both sides, paired by case ID and repetition,
  in an alternating or randomized order to reduce time-of-day bias.
- **Deterministic assertions**: exact, case-insensitive and normalized match, keywords,
  contains/not-contains, JSON validity, JSON Schema (Draft 2020-12), required fields, field
  types and values, regular expressions with safety limits, numeric tolerance, tool calls,
  response outcome, and trusted custom Python checks you register in code.
- **Structured-output conformance** that keeps four things apart: whether provider enforcement
  was requested, whether the output parsed, whether it validated, and whether your business
  rules passed.
- **Tool-call comparison** across OpenAI `function_call` items and Claude `tool_use` blocks,
  with deterministic tool fixtures for multi-step cases. Real tools are never executed.
- **Scripted multi-turn cases** rendered for each provider, including replayed tool turns.
- **Usage, latency and cost**: provider accounting rules applied correctly (OpenAI cache tokens
  are part of `input_tokens`; Anthropic's are added to it), percentiles with a documented
  method, and `Decimal` cost estimates from versioned pricing snapshots you supply.
- **Statistics with caution**: Wilson intervals for pass rates, an exact McNemar test for
  paired pass/fail changes, and "inconclusive" labels when samples are small.
- **Regression detection** between runs, refusing to compare different datasets unless you
  map them, and reporting dataset, configuration and evaluator version changes.
- **Readiness assessment** from explicit criteria: `READY`, `READY_WITH_WARNINGS`, `BLOCKED`,
  `INCONCLUSIVE`, with blockers, missing evidence and recommendations. No opaque score.
- **Reports** in JSON (sealed with a SHA-256 digest), Markdown, HTML, JUnit XML and GitHub
  Actions annotations.
- **Live-mode safety**: explicit authorization, a spending ceiling checked before every request,
  request, token and retry budgets, rate limits, a circuit breaker, cancellation, and a
  checkpoint ledger so a resumed or retried run never pays twice for completed requests.
- **Server mode**: FastAPI, PostgreSQL, Redis workers, organizations, projects, roles, API keys,
  audit logs, and a React dashboard. Optional LLM-as-judge grading with disclosures.

## Architecture

```text
 migration.yaml ─► Compatibility analyzer ─► findings
                         │
 dataset ─► validator ─► Paired runner ──► source adapter (OpenAI Responses | Anthropic Messages)
                         │            └──► target adapter
                         ▼
              Normalized responses ─► Deterministic evaluators ─► paired results
                         │
        usage · latency · cost · statistics ─► Evaluation report (sealed)
                         │
          Readiness policy ─► assessment ─► CLI exit code · REST API · dashboard · CI outputs
```

One engine serves the SDK, the CLI, the REST API and the workers. Provider adapters are split
into pure functions (build a request, normalize a raw response, continue a tool round) and a
thin transport over the official SDK, so recorded responses replay through exactly the same
code as live calls. See [docs/architecture.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/architecture.html).

## Installation

Python 3.11 or later.

```bash
pip install wisen-modelmigration                       # offline analysis, reports, CLI, SQLite
pip install "wisen-modelmigration[openai]"             # + OpenAI SDK for live evaluation
pip install "wisen-modelmigration[anthropic]"          # + Anthropic SDK for live evaluation
pip install "wisen-modelmigration[openai,anthropic]"   # both providers
pip install "wisen-modelmigration[server]"             # FastAPI, PostgreSQL driver, Redis/RQ
pip install "wisen-modelmigration[all]"                # everything
```

The base install needs neither provider SDK. Importing the package never imports an SDK and
never makes a network call.

## Offline quick start

```bash
wisen-migrate init my-migration     # starter migration.yaml, dataset, policy, pricing template
wisen-migrate check examples/data/migration.yaml
wisen-migrate evaluate examples/data/migration.yaml --markdown report.md --html report.html
```

Or in Python:

```python
from wisen_modelmigration import (
    MigrationConfig, MigrationDataset, MigrationRunner, ModelTarget, RequestPolicy, TestCase,
    assess_migration, check_compatibility,
)

config = MigrationConfig(
    name="customer-support-migration",
    source=ModelTarget(provider="openai", model="configured-openai-model"),
    target=ModelTarget(provider="anthropic", model="configured-claude-model"),
    request_policy=RequestPolicy(instructions="Answer with one word.", max_output_tokens=50),
)
dataset = MigrationDataset(
    name="support-regression",
    cases=[
        TestCase(id="case-001", input="Classify: 'I was charged twice.'", expected_output="billing",
                 match="case_insensitive", tags=["classification"]),
        TestCase(id="case-002", input="Summarize this customer issue.", expected_keywords=["refund", "delivery"]),
    ],
)

print(check_compatibility(config=config).render_text())
report = MigrationRunner(config, dataset, recordings="recordings.json").run(mode="offline")
print(report.summary)
print(assess_migration(report, {"minimum_pass_rate": 0.95}).status)
```

Model IDs are free-form strings: use the IDs you actually deploy. The package does not ship a
list of models, because model IDs and capabilities change often. Capabilities you know are
declared in `ModelTarget.capabilities`; anything undeclared is reported as `UNKNOWN`.

Offline mode replays *recorded responses* (raw provider JSON). You can write them by hand, export
them from your logs, or save them from a live run with `--record-to`. The format is documented
in [docs/datasets.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/datasets.html#recordings).

## Live evaluation

Live evaluation sends paid requests. It refuses to start unless **all** of these hold:

1. you authorize it explicitly (`allow_live=True`, or `--authorize-live` on the CLI);
2. a spending ceiling is set (`budget_usd`) and the pricing snapshot has input and output rates
   for both models, so every request can be bounded *before* it is sent;
3. every request has an output-token limit (`request_policy.max_output_tokens`);
4. the provider SDKs are installed and credentials are in the environment
   (`OPENAI_API_KEY`; `ANTHROPIC_API_KEY` or an `ant auth login` profile).

```bash
export OPENAI_API_KEY=...        # never put keys in migration files: they are rejected
export ANTHROPIC_API_KEY=...     # or: ant auth login
wisen-migrate evaluate migration.yaml --mode live --authorize-live \
  --budget-usd 5.00 --max-requests 300 --repetitions 3 \
  --checkpoint run.ckpt.jsonl --run-id support-2026-01 --record-to recordings.json
```

```python
report = runner.run(mode="live", allow_live=True, budget_usd=5.00, max_requests=300, repetitions=3)
```

Before each request the runner reserves a pessimistic worst case (request size and output limit
times the configured rates) and refuses the request if it would not fit. After the response it
charges the cost of the reported usage instead. The SDKs' own retries are disabled; the runner
retries rate limits, timeouts and server errors itself, within per-request and per-run budgets,
honouring `retry-after`. Authentication, permission and model-not-found errors stop the run. With
`--checkpoint`, rerunning the same `--run-id` reuses every completed response. Spending figures
are estimates, not a financial guarantee: provider billing can include charges this package
cannot see.

## OpenAI to Claude

```yaml
# migration.yaml
name: support-openai-to-claude
source:
  provider: openai
  model: your-openai-model-id
  request_parameters: {reasoning: {effort: low}}
target:
  provider: anthropic
  model: your-claude-model-id
  request_parameters: {output_config: {effort: low}}
  capabilities: {supports_structured_output: true}
request_policy:
  instructions: You are the ACME support assistant.
  max_output_tokens: 800          # required: Anthropic needs max_tokens; live mode needs a bound
dataset: dataset.jsonl
pricing: pricing.yaml
policy: policy.yaml
```

Typical findings for this direction: `temperature`/`top_p` have no counterpart on the current
Anthropic Messages API (API version 2026-10-21 rejects them); `previous_response_id` or stored
prompts have to become client-side history and explicit instructions; prompt caching must be
requested with `cache_control`; reasoning settings use different scales. See
[examples/openai_to_claude.py](https://github.com/Wisen-IT-Solutions-Pvt-Ltd/wisen-modelmigration/blob/main/examples/openai_to_claude.py).

## Claude to OpenAI

Typical findings: `stop_sequences` have no Responses API counterpart; `thinking` and
`output_config.effort` do not map onto `reasoning.effort`; OpenAI strict JSON Schema mode needs
every property listed in `required`. See [examples/claude_to_openai.py](https://github.com/Wisen-IT-Solutions-Pvt-Ltd/wisen-modelmigration/blob/main/examples/claude_to_openai.py).

## Same-provider upgrades

Model A to model B on the same provider uses the same workflow; the compatibility analysis is
usually short, and the evaluation carries the weight. See
[examples/same_provider_upgrade.py](https://github.com/Wisen-IT-Solutions-Pvt-Ltd/wisen-modelmigration/blob/main/examples/same_provider_upgrade.py), which also shows local
persistence with `MigrationClient(storage="sqlite:///migration.db")`.

## Datasets

JSON, JSON Lines, YAML and CSV are supported. A case carries an input (text or a scripted
conversation), optional context, expectations, tags, a priority (`critical` cases must pass for
`require_all_critical_tests`) and a weight:

```json
{"id": "triage-001", "input": "Triage this ticket as JSON: 'Double charge on invoice 2041.'",
 "expected_schema": {"type": "object", "properties": {"category": {"enum": ["billing", "shipping"]}}, "required": ["category"]},
 "assertions": [{"type": "field_equals", "path": "category", "value": "billing"}],
 "tags": ["structured"], "priority": "high"}
```

Datasets are validated before anything runs (duplicate IDs, invalid schemas, unknown or unsafe
assertions, unregistered custom checks, dangling tool results) and fingerprinted, so a report
names exactly what was evaluated. Cases are never modified during a run. Do not put real customer
data in shared datasets. Details: [docs/datasets.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/datasets.html).

## Request compatibility analysis

```python
from wisen_modelmigration import check_compatibility

report = check_compatibility(source_config, target_config, request_policy=policy)
print(report.status)            # COMPATIBLE | REQUIRES_ADAPTATION | INCOMPATIBLE | UNKNOWN
print(report.render_text())
print(report.recommendations)
```

```text
[UNVERIFIED] STRUCTURED_OUTPUT_DIFFERENCE
  structured output is enforced by different mechanisms
  Source: OpenAI Responses JSON Schema output (text.format)
  Target: Anthropic Messages structured output (output_config.format)
  Finding: Both configurations express a JSON Schema requirement, but supported schema
  constraints and failure modes (refusals, truncation) may differ.
  Recommendation: Run structured-output conformance tests before migration approval.
```

`COMPATIBLE` means the checked configuration can be represented on the target under the
documented rules; it does not mean the models behave the same. The full list of checks is in
[docs/providers.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/providers.html).

## Structured-output testing

```python
from wisen_modelmigration import evaluate_schema

result = evaluate_schema(response_text, expected_schema)
print(result.parsed, result.valid, result.errors, result.missing_fields)
```

In a run, each response with a schema records the four conditions separately, and the report
gives conformance rates, refusals, truncations and the most frequently omitted fields per side.
Value constraints such as `pattern`, `minimum` or `format` are flagged as *unverified* for
provider-side enforcement and always validated application-side.

## Tool-call evaluation

```python
from wisen_modelmigration import compare_tool_calls

result = compare_tool_calls(source.tool_calls, target.tool_calls,
                            expected_tools=[{"name": "get_order_status", "arguments": {"order_id": "demo-123"}}])
print(result.same_tools, result.same_arguments, result.issues)
```

Checks cover tool choice, required and expected arguments, argument JSON validity, schema
validity against the tool definition, counts, ordering, unexpected calls and parallel calls.
For multi-step cases, declare `tool_fixtures`: when every call in a round matches a fixture, the
fixture results are sent back and the conversation continues, up to `max_tool_rounds`.

## Latency, tokens and cost

Latency summaries give the mean, median, p90, p95, minimum and maximum (linear interpolation
between closest ranks), and the paired comparison is marked inconclusive below 20 paired samples.
Time to first token is not measured in 0.1.0 because requests are not streamed.

Token usage is normalized to documented meanings (all input, uncached input, cache reads, cache
writes, output, reasoning), with missing fields kept as missing rather than zero.

```python
from wisen_modelmigration import compare_costs

result = compare_costs(source_usage, target_usage, pricing_snapshot,
                       source_model="openai:your-model", target_model="anthropic:your-model")
print(result.source_cost.amount, result.target_cost.amount, result.difference, result.complete)
```

The package ships **no prices**. Run `wisen-migrate pricing-template migration.yaml`, copy the
current rates from the providers' pricing pages, and record the source and date. A component
whose rate is missing makes the estimate incomplete; it is never priced as zero. See
[docs/cost-accounting.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/cost-accounting.html).

## Regression analysis

```python
from wisen_modelmigration import compare_runs

comparison = compare_runs(baseline_report, candidate_report)       # target side by default
print(comparison.regressions, comparison.improvements, comparison.notes)
```

```bash
wisen-migrate compare --baseline last-release.json --candidate results.json --fail-on-regression
```

## Readiness policies

```yaml
# policy.yaml - your acceptance criteria (the numbers here are examples, not recommendations)
name: support-release-gate
minimum_pass_rate: 0.95
maximum_pass_rate_drop: 2          # percentage points versus the source
minimum_schema_pass_rate: 0.99
minimum_tool_pass_rate: 0.98
maximum_error_rate: 0.02
maximum_latency_regression_percent: 20
maximum_cost_increase_percent: 15
require_all_critical_tests: true
require_human_approval: false
```

Any blocking criterion not met gives `BLOCKED`; missing evidence (an incomplete run, no pricing
for a cost criterion, too few cases) gives `INCONCLUSIVE`; warnings (weak statistics,
compatibility findings, unverified prices) give `READY_WITH_WARNINGS`. `READY` means the target
met your criteria on the recorded test conditions; it is not a guarantee about production, and
nothing in this package changes a production configuration. See
[docs/migration-policies.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/migration-policies.html).

## CI integration

```yaml
- run: pip install wisen-modelmigration
- run: wisen-migrate check migration.yaml --fail-on incompatible
- run: wisen-migrate evaluate migration.yaml --mode offline --junit junit.xml --github -o results.json
- run: wisen-migrate assess --run results.json --policy policy.yaml
```

| Exit code | Meaning |
|---|---|
| 0 | policy passed (`READY` or `READY_WITH_WARNINGS`; use `--strict-warnings` to fail on warnings) |
| 1 | policy failed (`BLOCKED`), compatibility gate failed, or regressions with `--fail-on-regression` |
| 2 | configuration, dataset or usage error |
| 3 | evaluation incomplete or readiness `INCONCLUSIVE` |
| 4 | infrastructure or provider error (authentication, missing SDK) |

`--github` writes annotations and a step summary. Live evaluations never run in CI unless your
workflow passes `--mode live --authorize-live` with a budget and provider secrets. The package
never comments on pull requests or changes repositories.

## Dashboard and REST API

`wisen-migrate serve` starts the versioned REST API (OpenAPI at `/api/docs`). Evaluations and
comparisons run as background jobs; request handlers never call a provider. The React dashboard
(`dashboard/`) shows the migration overview, dataset explorer, paired evaluation results,
source-versus-target comparison, regression explorer and readiness report, all from the API.
See [docs/api.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/api.html).

## Security and privacy

- Provider credentials come only from the environment; configuration files and request
  parameters that contain credential-shaped keys or values are rejected. Secrets never appear in
  logs, reports, API responses or job payloads.
- Content capture is configurable: `full`, `redacted` (local default: secrets, e-mail addresses,
  phone and card numbers masked) or `metadata_only` (server default).
- Dataset files are parsed with safe loaders; code in a dataset is never executed. Custom checks
  must be registered in Python. Regular expressions are length-limited, structurally screened
  for catastrophic backtracking and time-limited.
- Server mode enforces authentication and project-scoped authorization on every request, with
  scrypt-hashed passwords, HMAC-hashed API keys and sessions, audit logs, request size limits,
  rate limits and security headers. Live evaluation needs a server switch, a project switch set by
  an organization administrator, and a budget ceiling.
- LLM-as-judge grading is off by default and requires explicit permission to send content.

See [docs/security.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/security.html).

## Deployment

```bash
cp .env.example .env              # replace every value
docker compose up -d --build      # postgres, redis, migrate, api, worker, dashboard
docker compose run --rm api wisen-migrate create-admin --email you@example.com --organization acme
```

Ports bind to 127.0.0.1; put a TLS-terminating proxy in front. See [docs/deployment.md](https://wisen-it-solutions-pvt-ltd.github.io/wisen-modelmigration/deployment.html).

## Limitations

- Results describe the tested cases under the recorded conditions. Model outputs are not
  deterministic, even with a seed; use repetitions for anything probabilistic.
- Requests are not streamed, so time to first token and streaming parsers are not tested.
- The OpenAI adapter uses the Responses API and the Anthropic adapter the GA Messages API;
  Chat Completions, beta-only Anthropic parameters, Batches and provider-hosted tools are not
  executed (hosted tools are reported as findings).
- Tool calls are answered from deterministic fixtures only; live tool execution is not
  implemented.
- Provider-side JSON Schema support is not modelled per model; value constraints are reported as
  unverified and validated application-side.
- Cost is estimated from reported usage and your pricing snapshot. Service tiers, batch
  discounts, long-context surcharges, tool fees and credits are not modelled.
- The regex safety screen is conservative and rejects some safe patterns (for example a repeated
  group containing an alternation); rewrite them or use a custom check.
- Pattern-based redaction cannot guarantee that every sensitive value is removed.
- PDF export is not included; render the HTML report to PDF if you need one.
- The in-process API rate limiter is per process; use a gateway limiter for several replicas.

## Contributing

```bash
git clone https://github.com/Wisen-IT-Solutions-Pvt-Ltd/wisen-modelmigration.git
cd wisen-modelmigration
pip install -e ".[dev]"
ruff check src tests examples && ruff format --check src tests examples && mypy
pytest                                                      # SQLite, recorded fixtures, no credentials
WMM_TEST_POSTGRES_URL=postgresql+psycopg://... pytest       # also runs storage, API and worker tests on PostgreSQL
pytest -m performance -s tests/performance                  # synthetic workload measurements
cd dashboard && npm ci && npm run typecheck && npm test && npm run build
python tests/fixtures/build_fixtures.py                     # regenerate SDK-validated provider fixtures
```

New evaluators need a stable type name, a version, tests for PASS, FAIL and ERROR, and must never
return PASS when they cannot decide. Please report bugs with a sanitized dataset and recording
that reproduce them.

## Who uses it

Wisen IT Solutions uses this package to teach model evaluation and safe provider migration in
our [ChatGPT Code Developer Training](https://pythontrainingcourses.com/ai-tools/chatgpt-developer-training/ "ChatGPT Code Developer Training")
and
[Claude Certified Developer Training](https://pythontrainingcourses.com/ai-tools/claude-certified-developer-training/ "Claude Certified Developer Training").
Participants migrate a working assistant between OpenAI and Claude and defend the decision with
a readiness report.

## Support

For bug reports or feature requests, open an issue on
[GitHub](https://github.com/Wisen-IT-Solutions-Pvt-Ltd/wisen-modelmigration/issues).
For other questions, email [info@wisenitsolutions.com](mailto:info@wisenitsolutions.com). Please
include your `wisen-modelmigration` version and, where possible, a sanitized dataset and recording.

## Authors and license

Kannan Wisen (Kannan Subash) and Gym Prathap,
[Wisen IT Solutions](https://pythontrainingcourses.com "Python training courses by Wisen IT Solutions"), Chennai, India.

Released under the MIT License. See the `LICENSE` file.
