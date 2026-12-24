# Security and privacy

## Credentials

- Provider credentials are read from the environment by the official SDKs (`OPENAI_API_KEY`;
  `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or an `ant auth login` profile).
- Migration files and `request_parameters` are scanned at any depth; credential-shaped keys
  (`api_key`, `authorization`, `x-api-key`, `secret`, `password`, ...) and values (`Bearer ...`,
  `sk-...`, AWS access keys) are rejected.
- Credentials are never written to reports, recordings, logs, API responses, the database or job
  payloads. In server mode only the worker has provider keys.
- Provider error messages are discarded (they can echo request content); only the error class,
  status code and request ID are kept.

## Content capture

| Level | Stored and exported |
|---|---|
| `full` | model text, structured values, tool arguments, evaluator observations |
| `redacted` (local default) | the same, with API keys, bearer tokens, e-mail addresses, card and phone numbers masked |
| `metadata_only` (server default) | verdicts, statuses, outcomes, usage, latency, evaluator reasons; no model content |

Evaluation always runs on the unredacted response in memory. Checkpoint files and recordings hold
full raw responses because they exist to resume or replay runs: keep them private. Pattern-based
redaction cannot guarantee that every sensitive value is caught.

## Untrusted inputs

- Datasets, recordings and configuration are parsed with `json` and `yaml.safe_load`; nothing in
  them is executed. Custom assertions exist only as Python functions registered in your process.
- Regular expressions are length-limited, structurally screened for catastrophic backtracking,
  input-limited and time-limited.
- JSON Schemas are checked against the meta-schema and depth-limited.
- Reports escape all model and dataset text: the HTML report has a restrictive
  Content-Security-Policy and no scripts; Markdown neutralizes HTML; JUnit uses an XML library;
  GitHub annotations escape workflow-command syntax. The dashboard renders text only (no
  `dangerouslySetInnerHTML`).

## Spending controls

Live evaluation requires explicit authorization, a positive budget and prices for both models.
Before each request the guard reserves a worst-case cost: the UTF-8 size of the serialized request
plus a framing allowance as an input-token bound (byte-level tokenizers produce at most about one
token per byte; this is a deliberately pessimistic heuristic), times the higher of the input and
cache-write rates, plus the output limit times the output rate. A request that does not fit in the
remaining budget is refused and the run stops. After the response the reservation is replaced by
the cost of the reported usage. Timeouts and connection errors keep their reservation, because the
provider may have billed them.

Further limits: a request ceiling (every attempt counts), a token ceiling, per-request retries and
a per-run retry budget, per-provider requests per minute and concurrency, and a circuit breaker
after consecutive provider errors. Authentication, permission and not-found errors stop the run.
Checkpoints prevent a resumed or retried run from paying again for completed requests; a request
that was in flight during a crash is reported as possibly billed twice.

These controls bound what this package sends. They are not a financial guarantee.

## Tools

Real tools are never executed. Multi-step cases answer tool calls from deterministic fixtures in
the dataset; a call without a matching fixture ends the case as a tool handoff.

## Server mode

- Every request is authenticated (`wms_` session tokens or `wmm_` project API keys) and authorized
  server-side for the requested project; the dashboard has no security role.
- Roles per project: viewer < evaluator < project administrator; organization administrators act
  as project administrators in their organization. Projects of other organizations, and projects a
  user is not a member of, return 404.
- API key scopes: `read`, `evaluate`, `manage`. Keys and session tokens are stored as HMAC-SHA256
  with the server secret; passwords with scrypt. Keys can be rotated with a grace period.
- Live evaluation needs `WMM_ALLOW_LIVE_EVALUATIONS=true` with `WMM_MAX_LIVE_BUDGET_USD`
  (required in production), the project's `live_evaluations_enabled` flag (set only by an
  organization administrator), a pricing snapshot and a budget within both ceilings. The worker
  checks these again before running.
- Request body limits, per-principal and login rate limits, security headers, structured errors
  that never echo input, and audit records for logins, project changes, keys, evaluations,
  assessments, approvals and exports.
- Sealed runs are immutable; completed reports carry a SHA-256 digest that `wisen-migrate assess`
  verifies before using a report file.
- Production mode refuses SQLite, short or placeholder secrets and wildcard CORS.

## Reporting vulnerabilities

Please e-mail info@wisenitsolutions.com rather than opening a public issue.
