"""FastAPI dependencies."""

from __future__ import annotations

from fastapi import Request

from ..exceptions import MigrationError
from ..platform import Platform
from .auth import Permission, Principal, ProjectAccess, authenticate, resolve_project


class RateLimitedError(MigrationError):
    code = "rate_limited"


def get_platform(request: Request) -> Platform:
    platform: Platform = request.app.state.platform
    return platform


def get_principal(request: Request) -> Principal:
    platform = get_platform(request)
    principal = authenticate(request, platform)
    if not request.app.state.limiter.allow(principal.actor):
        raise RateLimitedError("rate limit exceeded")
    request.state.principal = principal
    return principal


def access(request: Request, project: str | None, permission: Permission) -> ProjectAccess:
    principal: Principal = getattr(request.state, "principal", None) or get_principal(request)
    return resolve_project(get_platform(request), principal, project, permission)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"
