"""Authentication and authorization, enforced server-side on every request.

Credentials (``Authorization: Bearer ...``):

* ``wmm_...`` project API keys - bound to one project, scopes ``read``, ``evaluate``, ``manage``.
* ``wms_...`` user session tokens from ``POST /api/v1/auth/login``.

Roles per project: viewer < evaluator < project_admin. Organization administrators act as
project administrators on every project of their organization. A principal never reaches a
project of another organization; unknown and forbidden projects both return 404, so project
existence does not leak.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from fastapi import Request

from ..exceptions import AuthenticationError, AuthorizationError, NotFoundError
from ..platform import Platform
from ..security import parse_api_key
from ..storage.repositories import ROLE_RANK, ApiKeyInfo, ProjectInfo, UserInfo


class Permission(StrEnum):
    READ = "read"
    EVALUATE = "evaluate"
    MANAGE_PROJECT = "manage_project"


_ROLE_FOR = {Permission.READ: "viewer", Permission.EVALUATE: "evaluator", Permission.MANAGE_PROJECT: "project_admin"}
_SCOPE_FOR = {Permission.READ: "read", Permission.EVALUATE: "evaluate", Permission.MANAGE_PROJECT: "manage"}


@dataclass(frozen=True)
class Principal:
    kind: str  # "api_key" | "user"
    user: UserInfo | None = None
    api_key: ApiKeyInfo | None = None
    token: str | None = None

    @property
    def actor(self) -> str:
        if self.user is not None:
            return f"user:{self.user.id}"
        assert self.api_key is not None
        return f"key:{self.api_key.prefix}"


def bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def authenticate(request: Request, platform: Platform) -> Principal:
    token = bearer(request)
    if token is None:
        raise AuthenticationError("missing_credentials")
    if token.startswith("wmm_"):
        prefix = parse_api_key(token)
        key = platform.accounts.resolve_api_key(token, prefix) if prefix else None
        if key is None:
            raise AuthenticationError("invalid_api_key")
        return Principal(kind="api_key", api_key=key)
    if token.startswith("wms_"):
        user = platform.accounts.resolve_session(token)
        if user is None:
            raise AuthenticationError("invalid_session")
        return Principal(kind="user", user=user, token=token)
    raise AuthenticationError("invalid_credentials")


@dataclass(frozen=True)
class ProjectAccess:
    project: ProjectInfo
    role: str | None
    principal: Principal


def resolve_project(
    platform: Platform, principal: Principal, project_ref: str | None, permission: Permission
) -> ProjectAccess:
    if principal.kind == "api_key":
        key = principal.api_key
        assert key is not None
        project = platform.accounts.get_project(key.project_id)
        if project is None:
            raise AuthenticationError("invalid_api_key")
        if project_ref not in (None, "") and str(project_ref) not in (project.slug, str(project.id)):
            raise NotFoundError("project_not_found")
        if _SCOPE_FOR[permission] not in key.scopes:
            raise AuthorizationError("insufficient_scope")
        return ProjectAccess(project=project, role=None, principal=principal)
    user = principal.user
    assert user is not None
    if project_ref in (None, ""):
        raise NotFoundError("project_required")
    project = platform.accounts.find_project(user.organization_id, str(project_ref))
    if project is None:
        raise NotFoundError("project_not_found")
    role = platform.accounts.project_role(user, project.id)
    if role is None:
        raise NotFoundError("project_not_found")
    if ROLE_RANK[role] < ROLE_RANK[_ROLE_FOR[permission]]:
        raise AuthorizationError("insufficient_role")
    return ProjectAccess(project=project, role=role, principal=principal)


def require_user(principal: Principal) -> UserInfo:
    if principal.user is None:
        raise AuthorizationError("user_session_required")
    return principal.user


def require_org_admin(principal: Principal) -> UserInfo:
    user = require_user(principal)
    if user.org_role != "org_admin":
        raise AuthorizationError("org_admin_required")
    return user
