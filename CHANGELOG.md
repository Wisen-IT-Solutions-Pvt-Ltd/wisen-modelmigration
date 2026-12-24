# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-23

First release.

### Added

- Provider-neutral migration configuration (`MigrationConfig`, `ModelTarget`, `RequestPolicy`,
  `CapabilityProfile`, `PromptAdaptation`) with YAML/JSON project files.
- Request compatibility analyzer for the OpenAI Responses API and the Anthropic Messages API
  (API version 2026-10-21), with prompt-migration and tool-definition comparison.
- OpenAI and Anthropic adapters: request rendering, response normalization, tool-round
  continuation, error normalization; official SDKs as optional extras.
- Offline evaluation from recorded raw provider responses; live evaluation behind explicit
  authorization, spending, request, token and retry limits, rate limits, a circuit breaker,
  cancellation and resumable checkpoints.
- Dataset engine (JSON, JSONL, YAML, CSV) with validation and fingerprints; scripted multi-turn
  cases and deterministic tool fixtures.
- Deterministic evaluators, structured-output conformance, tool-call checks and comparison,
  trusted custom assertions, optional LLM-as-judge with calibration.
- Usage normalization, `Decimal` cost estimates from pricing snapshots, latency statistics,
  Wilson intervals and the exact McNemar test.
- Readiness assessment, run-to-run regression detection, sealed reports in JSON, Markdown, HTML,
  JUnit XML and GitHub Actions formats.
- `wisen-migrate` CLI with a documented exit-code contract.
- `MigrationClient` SDK with optional SQLite/PostgreSQL persistence.
- FastAPI server with organizations, projects, roles, API keys, audit logs, background jobs on
  Redis/RQ, and a React + TypeScript dashboard.
- Docker Compose deployment, GitHub Actions CI and documentation site.
