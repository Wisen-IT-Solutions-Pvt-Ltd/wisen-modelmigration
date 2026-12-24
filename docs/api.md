# REST API

Base path `/api/v1`. Interactive OpenAPI documentation: `/api/docs` (schema at `/api/openapi.json`).

Authenticate with `Authorization: Bearer <token>`: a session token from `POST /auth/login`
(`wms_...`) or a project API key (`wmm_...`). User sessions pass the project slug as the
`project` query parameter; API keys are bound to their project. Errors are
`{"error": {"code", "message", "request_id"}}`. Lists use cursor pagination
(`limit` up to 200, `cursor` from `next_cursor`).

| Method and path | Permission | Purpose |
|---|---|---|
| `GET /health`, `GET /ready` | none | liveness, readiness |
| `POST /auth/login`, `POST /auth/logout`, `GET /auth/me` | none / any | sessions |
| `GET /projects`, `POST /projects` | any / org admin | projects |
| `PATCH /projects/{project}` | project admin (spending fields: org admin) | name, retention, capture level, live switch, budget ceiling |
| `POST /users`, `PUT /projects/{project}/members` | org admin / project admin | users and roles |
| `POST,GET /projects/{project}/api-keys`, `POST .../{id}/rotate`, `DELETE .../{id}` | project admin | API keys |
| `POST /migrations` | evaluate | create from a `MigrationConfig`; returns the compatibility report |
| `GET /migrations`, `GET /migrations/{id}` | read | list with latest run and readiness; detail with compatibility and prompt findings |
| `POST /datasets` | evaluate | store a dataset (deduplicated by fingerprint) |
| `GET /datasets`, `GET /datasets/{id}`, `GET /datasets/{id}/cases` | read | datasets, validation, cases (filter by `tag`, `priority`) |
| `POST /pricing`, `GET /pricing` | evaluate / read | versioned pricing snapshots |
| `POST /evaluations` | evaluate | queue an evaluation: `{migration_id, dataset_id, mode, recordings? , budget_usd?, max_requests?, repetitions?}` |
| `GET /evaluations` | read | runs (filter `migration_id`, `status`) |
| `GET /evaluations/{id}` | read | run, key metrics, compatibility, latest assessment, approvals |
| `GET /evaluations/{id}/results` | read | paired results (filter `side`, `status`, `classification`, `case_id`, `critical`) |
| `POST /evaluations/{id}/assess` | evaluate | assess against a policy (body `{policy}` or the migration's policy) |
| `POST /evaluations/{id}/approve` | project admin (user session) | record a human approval of the report digest |
| `POST /comparisons`, `GET /comparisons`, `GET /comparisons/{id}` | evaluate / read | regression comparison between two sealed runs |
| `GET /reports/{run_id}?format=json\|markdown\|html\|junit&download=` | read | rendered report |
| `GET /jobs/{id}`, `POST /jobs/{id}/cancel` | read / evaluate | background job status and cancellation |
| `GET /audit` | project admin | audit records |

Evaluations and comparisons return `202` with a job ID. Poll `GET /jobs/{id}` (or the run) until
the job finishes. Offline evaluations carry the recordings in the request body (bounded by
`WMM_MAX_REQUEST_BYTES`); live evaluations are refused unless the server, the project and the
budget allow them (see [security.md](security.md#server-mode)).

```bash
TOKEN=$(curl -s -X POST localhost:8080/api/v1/auth/login -H 'content-type: application/json' \
  -d '{"email":"you@example.com","password":"..."}' | jq -r .token)
curl -s "localhost:8080/api/v1/migrations?project=default" -H "authorization: Bearer $TOKEN"
```
