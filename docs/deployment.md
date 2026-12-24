# Deployment

## Docker Compose

```bash
cp .env.example .env                       # replace every value (wisen-migrate generate-secret)
docker compose up -d --build
docker compose run --rm api wisen-migrate create-admin --email you@example.com --organization acme --project default
```

| Service | Role |
|---|---|
| `postgres` | PostgreSQL 16, persistent `pgdata` volume |
| `redis` | Redis 7 with a password and append-only persistence |
| `migrate` | runs `wisen-migrate db upgrade` once, then exits |
| `api` | FastAPI on 127.0.0.1:8000, health check `/api/v1/health` |
| `worker` | two RQ worker replicas; the only service with provider keys |
| `dashboard` | nginx serving the React build on 127.0.0.1:8080 and proxying `/api` |

Ports bind to the loopback interface only. Put a TLS-terminating reverse proxy in front for
remote access, and set `WMM_CORS_ORIGINS` only if the dashboard is served from another origin.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `WMM_ENV` | `development` | `production` enforces PostgreSQL, strong secrets, no wildcard CORS |
| `WMM_DATABASE_URL` | `sqlite:///./modelmigration.db` | SQLAlchemy URL (`postgresql+psycopg://...`) |
| `WMM_REDIS_URL` | unset | Redis for background jobs; without it an in-process queue is used |
| `WMM_SECRET_KEY` | required | 32+ characters; rotating it invalidates keys and sessions |
| `WMM_RETENTION_DAYS` | `90` | evaluation data retention (`0`/`never` to keep) |
| `WMM_ALLOW_LIVE_EVALUATIONS` | `false` | server-wide switch for paid evaluations |
| `WMM_MAX_LIVE_BUDGET_USD` | unset | server-wide ceiling per live run (required in production when live is enabled) |
| `WMM_MAX_REQUEST_BYTES` | 16 MiB | request body limit |
| `WMM_MAX_CASES_PER_DATASET` | 20000 | dataset size limit |
| `WMM_RATE_LIMIT_PER_MINUTE` | 600 | per principal |
| `WMM_LOGIN_RATE_LIMIT_PER_MINUTE` | 10 | per client IP |
| `WMM_SESSION_TTL_HOURS` | 12 | dashboard session lifetime |
| `WMM_JOB_TIMEOUT_SECONDS` | 3600 | RQ job timeout |
| `WMM_JOB_MAX_ATTEMPTS` | 3 | worker attempts per job |
| `WMM_CORS_ORIGINS` | unset | comma-separated origins |

## Database migrations

```bash
wisen-migrate db upgrade      # apply
wisen-migrate db current      # show the revision
```

Migrations are Alembic scripts shipped in the package (`storage/migrations`). Back up PostgreSQL
before upgrading.

## Without Docker

```bash
pip install "wisen-modelmigration[server,openai,anthropic]"
export WMM_SECRET_KEY=$(wisen-migrate generate-secret) WMM_DATABASE_URL=postgresql+psycopg://...
wisen-migrate db upgrade
wisen-migrate serve --host 127.0.0.1 --port 8080
WMM_REDIS_URL=redis://... wisen-migrate worker
cd dashboard && npm ci && npm run build      # serve dist/ and proxy /api to the API
```

## Operations

- `GET /api/v1/health` is liveness; `GET /api/v1/ready` checks the database, the schema revision
  and the queue.
- API and workers shut down gracefully on SIGTERM (uvicorn drains requests; RQ finishes the current
  job).
- A job interrupted by a worker crash is retried; completed provider requests are reused from the
  `provider_responses` ledger.
