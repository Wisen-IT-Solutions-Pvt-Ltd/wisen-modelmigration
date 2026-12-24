# Migration policies

A `MigrationPolicy` lists your acceptance criteria. The package recommends no values: choose
them for your application and risk.

| Field | Criterion |
|---|---|
| `minimum_pass_rate` | target pass rate (passed / passed + failed) |
| `maximum_pass_rate_drop` | target minus source pass rate, in percentage points, on paired verdicts |
| `minimum_schema_pass_rate` | target structured-output conformance |
| `minimum_tool_pass_rate` | target tool-call conformance |
| `maximum_error_rate`, `maximum_timeout_rate` | target provider errors / timeouts over requests sent |
| `maximum_latency_regression_percent` | change of the target median latency against the source |
| `maximum_p95_latency_ms` | target p95 latency |
| `maximum_cost_increase_percent` | estimated cost change; needs complete pricing (`require_complete_pricing`) |
| `minimum_judge_pass_rate` | optional, subjective; needs a judge report |
| `require_all_critical_tests` | every `critical` case passes on the target |
| `require_complete_run` | the run finished without skipped responses |
| `minimum_paired_cases` | paired verdicts needed before any decision |
| `block_on_incompatible` | an `INCOMPATIBLE` compatibility result blocks |
| `inconclusive_latency` | `warning` (default) or `missing_evidence` for too few latency samples |
| `require_human_approval` | an approval of this exact report digest is recorded |

## Decision

| Status | When |
|---|---|
| `BLOCKED` | a blocking criterion is not met |
| `INCONCLUSIVE` | otherwise, a criterion lacks evidence (incomplete run, no applicable cases, no pricing) |
| `READY_WITH_WARNINGS` | otherwise, warnings exist (compatibility findings, weak statistics, unverified prices, regressed cases, evaluator errors) |
| `READY` | every configured criterion is met and there is nothing to warn about |

There is no weighted score. Each criterion appears in the assessment with its observed value,
threshold and status, so a reviewer can see why the decision was made.

`READY` means the target met the criteria on the recorded test conditions. It does not guarantee
future production behaviour, and nothing in this package changes production configuration.

## Approvals

With `require_human_approval`, an approval must match the report digest. In server mode a project
administrator approves with `POST /api/v1/evaluations/{run_id}/approve`; the next assessment
includes it. In Python pass `approvals=[Approval(...)]` to `assess_migration`.
