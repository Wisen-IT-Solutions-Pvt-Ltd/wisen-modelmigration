# Architecture

wisen-modelmigration is a modular monolith: one Python package with a shared engine used by the
SDK, the CLI, the REST API and the background workers. There are no microservices.

```text
src/wisen_modelmigration/
  models/          Pydantic models: configuration, datasets, responses, results, policies
  compatibility/   request compatibility analyzer, parameter catalog, schema analysis, prompts, tools
  providers/       OpenAI Responses and Anthropic Messages adapters, recorded responses
  datasets/        loaders (JSON, JSONL, YAML, CSV) and validation
  evaluation/      deterministic assertions, structured output, tool checks, runner, budget,
                   checkpoints, aggregation, optional judges
  metrics/         usage normalization, pricing, latency, statistics
  migration/       readiness assessment, regression detection, comparison views
  reports/         JSON, Markdown, HTML, JUnit, GitHub output
  storage/         SQLAlchemy schema, repositories, Alembic migrations
  api/             FastAPI app, authentication, routes
  workers/         job queues (Redis/RQ, thread, sync) and job execution
  sdk/             MigrationClient
  cli.py           wisen-migrate
```

## Data flow

1. **Configuration.** `MigrationConfig` holds the source and target `ModelTarget`s, a shared
   `RequestPolicy` (instructions, tools, output schema, output limit), execution limits, an
   optional pricing snapshot, a readiness policy and an optional prompt adaptation for the target.
2. **Compatibility.** `check_compatibility` compares how both sides express the policy and their
   provider-native parameters. It is pure and runs offline.
3. **Preflight.** The runner validates the dataset and builds every native request for both sides
   before sending anything, so configuration errors cost nothing.
4. **Execution.** Each case and repetition becomes a pair job. Within a pair the two sides run
   one after the other (alternating which goes first by default); pairs run concurrently up to the
   configured limit. Offline mode looks up recorded responses; live mode calls the SDK.
5. **Normalization.** Adapters turn raw provider JSON into a `NormalizedResponse`: text,
   structured value, tool calls, outcome, usage, provider metadata. Reasoning content is never
   stored; only token counts.
6. **Evaluation.** `derive_assertions` turns case expectations into explicit assertions; each
   evaluator returns `PASS`, `FAIL`, `ERROR`, `SKIPPED` or `INCONCLUSIVE`. Provider errors and
   skips are not judged.
7. **Aggregation.** Side summaries and the paired comparison (McNemar, latency, cost).
8. **Report.** `EvaluationReport` with provenance, sealed with a SHA-256 digest of its content.
9. **Decision.** `assess_migration` applies a `MigrationPolicy` and returns a
   `ReadinessAssessment`.

## Provider adapters

Each adapter has two halves:

- *pure functions*: `build_request`, `validate_request`, `normalize_response`,
  `continue_request` (append tool results for the next round) and `normalize_error`;
- *transport*: `generate` / `agenerate` using the official SDK, imported lazily, with SDK retries
  disabled so the runner counts and budgets every attempt.

Recorded responses are raw provider JSON, so offline evaluation runs exactly the same
normalization as live evaluation. Test fixtures are validated against the SDK response types
(`tests/fixtures/build_fixtures.py`).

## Failure domains

A side result records *why* it has no verdict:

| Domain | Example | Counted as |
|---|---|---|
| `model_behavior` | wrong answer, invalid JSON, wrong tool | FAIL |
| `provider` | rate limit after retries, 5xx, timeout | ERROR, in the error rate |
| `evaluator` | misconfigured or crashing evaluator | ERROR, never PASS |
| `infrastructure` | budget reached, cancelled, circuit breaker open, no recording | SKIPPED |

Pass rates are `passed / (passed + failed)`; errors and skips are reported separately, so a
provider outage never shows up as a quality regression and vice versa.

## Persistence

SQLite for local use, PostgreSQL for servers, one Alembic migration history. Tables:
organizations, projects, users, project members, sessions, API keys, pricing snapshots, model
configs, migrations, datasets, test cases, evaluation policies, evaluation runs, evaluation
results, provider responses (the request ledger and checkpoint), tool call results, comparison
reports, readiness assessments, approvals, jobs and audit logs. Every evaluation row carries a
project ID and every repository method filters on it. A finished run is sealed: the ORM refuses
updates to it and to its stored results.

## Background jobs

The API creates a run and a job (idempotency key derived from the run ID) and enqueues the job
ID. A worker claims the job atomically, runs the evaluation with a database checkpoint, and seals
the report. A redelivered job is not claimed twice; a retried job reuses every completed provider
response; a sealed run is never executed again. Worker retries (infrastructure) are distinct from
evaluation repetitions (part of the run definition).
