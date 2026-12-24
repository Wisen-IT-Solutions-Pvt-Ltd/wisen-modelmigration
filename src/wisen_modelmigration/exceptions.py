"""Typed exceptions.

Every exception carries a stable ``code`` used in CLI output, API error bodies and stored
error records. Messages never contain credentials or request content.

The hierarchy separates the four failure domains the evaluation engine keeps apart:

* configuration and input problems (``ConfigurationError``, ``DatasetError``),
* provider reliability (``ProviderError`` and subclasses),
* evaluation infrastructure (``BudgetExceededError``, ``EvaluationCancelledError``, ...),
* evaluator failures (``EvaluatorError``).
"""

from __future__ import annotations


class MigrationError(Exception):
    """Base class for all package errors."""

    code = "migration_error"


class ConfigurationError(MigrationError):
    code = "configuration_error"


class UnsupportedProviderError(ConfigurationError):
    code = "unsupported_provider"


class UnsupportedComparisonError(ConfigurationError):
    code = "unsupported_comparison"


class DatasetError(MigrationError):
    code = "invalid_dataset"


class ValidationError(MigrationError):
    code = "validation_error"


class PricingError(MigrationError):
    code = "invalid_pricing"


class UsageError(MigrationError):
    code = "invalid_usage"


class EvaluatorError(MigrationError):
    """An evaluator could not produce a verdict (never counted as a pass)."""

    code = "evaluator_error"


class UnsafeAssertionError(EvaluatorError):
    code = "unsafe_assertion"


class LiveModeNotAuthorizedError(MigrationError):
    code = "live_mode_not_authorized"


class MissingCredentialsError(ConfigurationError):
    code = "missing_credentials"


class BudgetExceededError(MigrationError):
    code = "budget_exceeded"


class EvaluationCancelledError(MigrationError):
    code = "evaluation_cancelled"


class ImmutableRecordError(MigrationError):
    code = "immutable_record"


class ProviderError(MigrationError):
    """A provider call failed. ``kind`` is one of the normalized kinds in ``ERROR_KINDS``."""

    code = "provider_error"

    def __init__(
        self,
        message: str,
        *,
        kind: str = "unknown",
        status_code: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after = retry_after
        self.request_id = request_id


# Normalized provider error kinds.
ERROR_KINDS = (
    "authentication",
    "permission",
    "not_found",
    "invalid_request",
    "rate_limit",
    "timeout",
    "connection",
    "server",
    "overloaded",
    "malformed_response",
    "sdk_missing",
    "unknown",
)
RETRYABLE_KINDS = frozenset({"rate_limit", "timeout", "connection", "server", "overloaded"})


class AuthenticationError(MigrationError):
    """API (server) authentication failure."""

    code = "authentication_failed"


class AuthorizationError(MigrationError):
    code = "forbidden"


class NotFoundError(MigrationError):
    code = "not_found"


class PayloadTooLargeError(MigrationError):
    code = "payload_too_large"


class ConflictError(MigrationError):
    code = "conflict"
