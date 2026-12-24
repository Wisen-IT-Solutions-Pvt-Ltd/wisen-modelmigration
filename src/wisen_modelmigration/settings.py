"""Server settings from ``WMM_*`` environment variables.

Production mode (``WMM_ENV=production``) refuses insecure configurations: a missing or short
secret key, SQLite, wildcard CORS, or live evaluation without a global spending ceiling.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from .exceptions import ConfigurationError

MIN_SECRET_LENGTH = 32


def _int(env: dict[str, str], key: str, default: int) -> int:
    value = env.get(key)
    if value in (None, ""):
        return default
    try:
        return int(value)
    except ValueError:
        raise ConfigurationError(f"{key} must be an integer") from None


def _bool(env: dict[str, str], key: str, default: bool = False) -> bool:
    value = env.get(key)
    if value in (None, ""):
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _decimal(env: dict[str, str], key: str) -> Decimal | None:
    value = env.get(key)
    if value in (None, ""):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        raise ConfigurationError(f"{key} must be a number") from None


@dataclass(frozen=True)
class Settings:
    env: str = "development"
    database_url: str = "sqlite:///./modelmigration.db"
    redis_url: str | None = None
    secret_key: str = field(default="", repr=False)
    max_request_bytes: int = 16 * 1024 * 1024
    max_cases_per_dataset: int = 20_000
    max_sync_offline_cases: int = 200
    rate_limit_per_minute: int = 600
    login_rate_limit_per_minute: int = 10
    cors_origins: tuple[str, ...] = ()
    session_ttl_hours: int = 12
    retention_days: int | None = 90
    allow_live_evaluations: bool = False
    max_live_budget_usd: Decimal | None = None
    log_level: str = "INFO"
    job_timeout_seconds: int = 3600
    job_max_attempts: int = 3
    queue_name: str = "modelmigration"
    worker_threads: int = 2

    @property
    def production(self) -> bool:
        return self.env == "production"

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None, **overrides: Any) -> Settings:
        env = dict(os.environ if environ is None else environ)
        retention = env.get("WMM_RETENTION_DAYS")
        values: dict[str, Any] = {
            "env": env.get("WMM_ENV", "development").strip().lower(),
            "database_url": env.get("WMM_DATABASE_URL", "sqlite:///./modelmigration.db"),
            "redis_url": env.get("WMM_REDIS_URL") or None,
            "secret_key": env.get("WMM_SECRET_KEY", ""),
            "max_request_bytes": _int(env, "WMM_MAX_REQUEST_BYTES", 16 * 1024 * 1024),
            "max_cases_per_dataset": _int(env, "WMM_MAX_CASES_PER_DATASET", 20_000),
            "max_sync_offline_cases": _int(env, "WMM_MAX_SYNC_OFFLINE_CASES", 200),
            "rate_limit_per_minute": _int(env, "WMM_RATE_LIMIT_PER_MINUTE", 600),
            "login_rate_limit_per_minute": _int(env, "WMM_LOGIN_RATE_LIMIT_PER_MINUTE", 10),
            "cors_origins": tuple(o.strip() for o in env.get("WMM_CORS_ORIGINS", "").split(",") if o.strip()),
            "session_ttl_hours": _int(env, "WMM_SESSION_TTL_HOURS", 12),
            "retention_days": None if retention in ("0", "none", "never") else _int(env, "WMM_RETENTION_DAYS", 90),
            "allow_live_evaluations": _bool(env, "WMM_ALLOW_LIVE_EVALUATIONS"),
            "max_live_budget_usd": _decimal(env, "WMM_MAX_LIVE_BUDGET_USD"),
            "log_level": env.get("WMM_LOG_LEVEL", "INFO").upper(),
            "job_timeout_seconds": _int(env, "WMM_JOB_TIMEOUT_SECONDS", 3600),
            "job_max_attempts": _int(env, "WMM_JOB_MAX_ATTEMPTS", 3),
            "queue_name": env.get("WMM_QUEUE_NAME", "modelmigration"),
            "worker_threads": _int(env, "WMM_WORKER_THREADS", 2),
        }
        values.update(overrides)
        settings = cls(**values)
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.env not in ("development", "production", "test"):
            raise ConfigurationError("WMM_ENV must be development, production or test")
        if not self.secret_key:
            raise ConfigurationError("WMM_SECRET_KEY is required (generate one with: wisen-migrate generate-secret)")
        if len(self.secret_key) < MIN_SECRET_LENGTH:
            raise ConfigurationError(f"WMM_SECRET_KEY must be at least {MIN_SECRET_LENGTH} characters")
        if self.production:
            if self.database_url.startswith("sqlite"):
                raise ConfigurationError("production mode requires PostgreSQL (WMM_DATABASE_URL)")
            if "*" in self.cors_origins:
                raise ConfigurationError("wildcard CORS origins are not allowed in production")
            if "change-me" in self.secret_key.lower():
                raise ConfigurationError("WMM_SECRET_KEY still holds the placeholder value")
            if self.allow_live_evaluations and self.max_live_budget_usd is None:
                raise ConfigurationError("WMM_ALLOW_LIVE_EVALUATIONS requires WMM_MAX_LIVE_BUDGET_USD in production")
        if self.max_request_bytes < 1024:
            raise ConfigurationError("WMM_MAX_REQUEST_BYTES is too small")
