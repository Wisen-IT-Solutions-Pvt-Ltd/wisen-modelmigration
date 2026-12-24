"""FastAPI application factory.

    uvicorn --factory wisen_modelmigration.api.app:create_app

Error responses are ``{"error": {"code", "message", "request_id"}}`` and never echo request
content or provider messages. Unexpected errors return a generic 500.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .._version import __version__
from ..exceptions import (
    AuthenticationError,
    AuthorizationError,
    BudgetExceededError,
    ConfigurationError,
    ConflictError,
    DatasetError,
    ImmutableRecordError,
    LiveModeNotAuthorizedError,
    MigrationError,
    NotFoundError,
    PayloadTooLargeError,
    PricingError,
    UnsupportedComparisonError,
    ValidationError,
)
from ..platform import Platform
from ..settings import Settings
from ..storage.database import Database
from .deps import RateLimitedError
from .middleware import RateLimiter, RequestContextMiddleware
from .routes import migrations, system

log = logging.getLogger("wisen_modelmigration.api")

_STATUS: list[tuple[type[MigrationError], int]] = [
    (AuthenticationError, 401),
    (AuthorizationError, 403),
    (LiveModeNotAuthorizedError, 403),
    (NotFoundError, 404),
    (ConflictError, 409),
    (ImmutableRecordError, 409),
    (PayloadTooLargeError, 413),
    (ValidationError, 422),
    (DatasetError, 422),
    (PricingError, 422),
    (ConfigurationError, 422),
    (UnsupportedComparisonError, 422),
    (BudgetExceededError, 422),
    (RateLimitedError, 429),
]
_SAFE_MESSAGES = {
    401: "Authentication failed.",
    403: "You do not have permission for this action.",
    404: "Not found.",
    429: "Too many requests.",
    500: "Internal server error.",
}


def _request_id(request: Request) -> str | None:
    value = request.scope.get("state", {}).get("request_id")
    return str(value) if value else None


def _error(request: Request, status: int, code: str, message: str) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else ({"Retry-After": "60"} if status == 429 else None)
    return JSONResponse(
        status_code=status,
        headers=headers,
        content={"error": {"code": code, "message": message, "request_id": _request_id(request)}},
    )


def create_app(
    settings: Settings | None = None, *, platform: Platform | None = None, db: Database | None = None, queue: Any = None
) -> FastAPI:
    settings = settings or (platform.settings if platform else Settings.from_env())
    logging.basicConfig(level=settings.log_level)
    platform = platform or Platform.create(settings, db=db, queue=queue)
    app = FastAPI(
        title="wisen-modelmigration",
        version=__version__,
        description="Migration qualification for OpenAI and Anthropic Claude models: compatibility, paired evaluation, "
        "regression detection and readiness decisions.",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.platform = platform
    app.state.limiter = RateLimiter(settings.rate_limit_per_minute)
    if settings.cors_origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        )
    app.add_middleware(RequestContextMiddleware, max_body_bytes=settings.max_request_bytes)

    @app.exception_handler(MigrationError)
    async def migration_error(request: Request, exc: MigrationError) -> JSONResponse:
        status = next((code for cls, code in _STATUS if isinstance(exc, cls)), 400)
        if status in (401, 403):
            log.warning(
                "request denied", extra={"status": status, "error": exc.code, "request_id": _request_id(request)}
            )
        message = _SAFE_MESSAGES.get(status) or str(exc)[:300]
        code = str(exc) if status in (401, 403, 404) and str(exc).replace("_", "").isalnum() else exc.code
        return _error(request, status, code, message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = sorted({".".join(str(p) for p in e.get("loc", ()) if p != "body") for e in exc.errors()})[:10]
        return _error(request, 422, "validation_error", f"Invalid request fields: {', '.join(fields)}")

    @app.exception_handler(RecursionError)
    async def recursion_error(request: Request, exc: RecursionError) -> JSONResponse:
        return _error(request, 400, "payload_nested_too_deeply", "Payload is nested too deeply.")

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error", extra={"exc_type": type(exc).__name__, "request_id": _request_id(request)})
        return _error(request, 500, "internal_error", _SAFE_MESSAGES[500])

    app.include_router(system.router)
    app.include_router(migrations.router)
    return app
