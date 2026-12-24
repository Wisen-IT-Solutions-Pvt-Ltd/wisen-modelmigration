"""Health, readiness, authentication, projects, members, API keys, jobs and audit."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import text

from ..._version import __version__
from ...exceptions import AuthenticationError
from ...platform import Platform
from ...storage.orm import utcnow
from ..auth import Permission, Principal, require_org_admin
from ..deps import RateLimitedError, access, client_ip, get_platform, get_principal
from ..schemas import (
    CreatedKeyResponse,
    CreateKeyRequest,
    CreateProjectRequest,
    CreateUserRequest,
    HealthResponse,
    JobResponse,
    LoginRequest,
    LoginResponse,
    MemberRequest,
    MeResponse,
    ProjectWithRole,
    ReadyResponse,
    UpdateProjectRequest,
)

router = APIRouter(prefix="/api/v1")


@router.get("/health", response_model=HealthResponse, tags=["system"])
def health() -> HealthResponse:
    """Liveness: the process is up. No dependencies are checked."""
    return HealthResponse(status="ok", version=__version__)


@router.get("/ready", response_model=ReadyResponse, tags=["system"], responses={503: {"model": ReadyResponse}})
def ready(response: Response, platform: Platform = Depends(get_platform)) -> ReadyResponse:
    """Readiness: database reachable and migrated, queue reachable."""
    db_state, revision = "ok", None
    try:
        with platform.db.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        revision = platform.db.current_revision()
        if revision is None:
            db_state = "not_migrated"
    except Exception:  # noqa: BLE001
        db_state = "unavailable"
    queue_state = "ok" if platform.queue is not None and platform.queue.ping() else "unavailable"
    ok = db_state == "ok" and queue_state == "ok"
    if not ok:
        response.status_code = 503
    return ReadyResponse(
        status="ok" if ok else "unavailable",
        database=db_state,
        schema_revision=revision,
        queue=f"{getattr(platform.queue, 'name', 'none')}:{queue_state}",
    )


@router.post("/auth/login", response_model=LoginResponse, tags=["auth"])
def login(body: LoginRequest, request: Request, platform: Platform = Depends(get_platform)) -> LoginResponse:
    if not request.app.state.limiter.allow(
        f"login:{client_ip(request)}", platform.settings.login_rate_limit_per_minute
    ):
        raise RateLimitedError("too many login attempts")
    user = platform.accounts.authenticate(body.email, body.password)
    if user is None:
        platform.audit.record(f"ip:{client_ip(request)}", "auth.login_failed")
        raise AuthenticationError("invalid_login")
    ttl = timedelta(hours=platform.settings.session_ttl_hours)
    token = platform.accounts.create_session(user.id, ttl)
    platform.audit.record(f"user:{user.id}", "auth.login", organization_id=user.organization_id)
    return LoginResponse(
        token=token,
        expires_at=utcnow() + ttl,
        user=user.model_dump(include={"id", "email", "display_name", "org_role"}),
    )


@router.post("/auth/logout", status_code=204, tags=["auth"])
def logout(principal: Principal = Depends(get_principal), platform: Platform = Depends(get_platform)) -> Response:
    if principal.token:
        platform.accounts.revoke_session(principal.token)
    return Response(status_code=204)


@router.get("/auth/me", response_model=MeResponse, tags=["auth"])
def me(principal: Principal = Depends(get_principal), platform: Platform = Depends(get_platform)) -> MeResponse:
    if principal.user is None:
        assert principal.api_key is not None
        project = platform.accounts.get_project(principal.api_key.project_id)
        return MeResponse(
            user=None,
            api_key_project=project.slug if project else None,
            projects=[ProjectWithRole(project=project, role=None)] if project else [],
        )
    projects = platform.accounts.projects_for_user(principal.user)
    return MeResponse(
        user=principal.user.model_dump(include={"id", "email", "display_name", "org_role"}),
        projects=[ProjectWithRole(project=p, role=r) for p, r in projects],
    )


@router.get("/projects", response_model=list[ProjectWithRole], tags=["projects"])
def list_projects(
    principal: Principal = Depends(get_principal), platform: Platform = Depends(get_platform)
) -> list[ProjectWithRole]:
    return me(principal, platform).projects


@router.post("/projects", response_model=ProjectWithRole, status_code=201, tags=["projects"])
def create_project(
    body: CreateProjectRequest,
    principal: Principal = Depends(get_principal),
    platform: Platform = Depends(get_platform),
) -> ProjectWithRole:
    user = require_org_admin(principal)
    project = platform.accounts.create_project(user.organization_id, body.slug, body.name, body.retention_days)
    platform.audit.record(
        principal.actor,
        "project.create",
        organization_id=user.organization_id,
        project_id=project.id,
        target=project.slug,
    )
    return ProjectWithRole(project=project, role="project_admin")


@router.patch("/projects/{project}", response_model=ProjectWithRole, tags=["projects"])
def update_project(
    project: str, body: UpdateProjectRequest, request: Request, platform: Platform = Depends(get_platform)
) -> ProjectWithRole:
    acc = access(request, project, Permission.MANAGE_PROJECT)
    changes = body.model_dump(exclude_none=True)
    if "live_evaluations_enabled" in changes or "max_live_budget_usd" in changes:
        require_org_admin(acc.principal)  # spending controls are organization-level decisions
    updated = platform.accounts.update_project(acc.project.id, **changes)
    platform.audit.record(
        acc.principal.actor,
        "project.update",
        project_id=acc.project.id,
        details={k: str(v) for k, v in changes.items()},
    )
    return ProjectWithRole(project=updated, role=acc.role)


@router.post("/users", status_code=201, tags=["projects"])
def create_user(
    body: CreateUserRequest, principal: Principal = Depends(get_principal), platform: Platform = Depends(get_platform)
) -> dict[str, object]:
    admin = require_org_admin(principal)
    user = platform.accounts.create_user(
        admin.organization_id, body.email, body.password, org_role=body.org_role, display_name=body.display_name
    )
    platform.audit.record(
        principal.actor, "user.create", organization_id=admin.organization_id, target=f"user:{user.id}"
    )
    return {"id": user.id, "email": user.email, "org_role": user.org_role}


@router.put("/projects/{project}/members", status_code=204, tags=["projects"])
def set_member(
    project: str, body: MemberRequest, request: Request, platform: Platform = Depends(get_platform)
) -> Response:
    acc = access(request, project, Permission.MANAGE_PROJECT)
    platform.accounts.set_membership(acc.project.id, body.user_id, body.role)
    platform.audit.record(
        acc.principal.actor,
        "member.set",
        project_id=acc.project.id,
        target=f"user:{body.user_id}",
        details={"role": body.role},
    )
    return Response(status_code=204)


@router.post("/projects/{project}/api-keys", response_model=CreatedKeyResponse, status_code=201, tags=["projects"])
def create_key(
    project: str, body: CreateKeyRequest, request: Request, platform: Platform = Depends(get_platform)
) -> CreatedKeyResponse:
    acc = access(request, project, Permission.MANAGE_PROJECT)
    expires = utcnow() + timedelta(days=body.expires_in_days) if body.expires_in_days else None
    creator = acc.principal.user.id if acc.principal.user else None
    key, info = platform.accounts.create_api_key(acc.project.id, body.name, body.scopes, creator, expires)
    platform.audit.record(
        acc.principal.actor,
        "api_key.create",
        project_id=acc.project.id,
        target=info.prefix,
        details={"scopes": body.scopes},
    )
    return CreatedKeyResponse(key=key, info=info)


@router.get("/projects/{project}/api-keys", tags=["projects"])
def list_keys(project: str, request: Request, platform: Platform = Depends(get_platform)) -> list[dict[str, object]]:
    acc = access(request, project, Permission.MANAGE_PROJECT)
    return [k.model_dump() for k in platform.accounts.list_api_keys(acc.project.id)]


@router.post("/projects/{project}/api-keys/{key_id}/rotate", response_model=CreatedKeyResponse, tags=["projects"])
def rotate_key(
    project: str, key_id: int, request: Request, platform: Platform = Depends(get_platform)
) -> CreatedKeyResponse:
    acc = access(request, project, Permission.MANAGE_PROJECT)
    key, info = platform.accounts.rotate_api_key(acc.project.id, key_id)
    platform.audit.record(acc.principal.actor, "api_key.rotate", project_id=acc.project.id, target=info.prefix)
    return CreatedKeyResponse(key=key, info=info)


@router.delete("/projects/{project}/api-keys/{key_id}", status_code=204, tags=["projects"])
def revoke_key(project: str, key_id: int, request: Request, platform: Platform = Depends(get_platform)) -> Response:
    acc = access(request, project, Permission.MANAGE_PROJECT)
    info = platform.accounts.revoke_api_key(acc.project.id, key_id)
    platform.audit.record(acc.principal.actor, "api_key.revoke", project_id=acc.project.id, target=info.prefix)
    return Response(status_code=204)


@router.get("/jobs/{job_id}", response_model=JobResponse, tags=["jobs"])
def get_job(
    job_id: str, request: Request, project: str | None = Query(None), platform: Platform = Depends(get_platform)
) -> JobResponse:
    acc = access(request, project, Permission.READ)
    job = platform.jobs.get(job_id, acc.project.id)
    return JobResponse.model_validate(job.model_dump())


@router.post("/jobs/{job_id}/cancel", response_model=JobResponse, tags=["jobs"])
def cancel_job(
    job_id: str, request: Request, project: str | None = Query(None), platform: Platform = Depends(get_platform)
) -> JobResponse:
    acc = access(request, project, Permission.EVALUATE)
    job = platform.jobs.request_cancel(job_id, acc.project.id)
    if job.kind == "evaluation" and job.status == "cancelled":
        platform.store.mark_run_cancelled(acc.project.id, job.params["run_id"])
    platform.audit.record(acc.principal.actor, "job.cancel", project_id=acc.project.id, target=job_id)
    return JobResponse.model_validate(job.model_dump())


@router.get("/audit", tags=["projects"])
def audit(
    request: Request,
    project: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    platform: Platform = Depends(get_platform),
) -> list[dict[str, object]]:
    acc = access(request, project, Permission.MANAGE_PROJECT)
    return platform.audit.list(acc.project.id, limit)


__all__ = ["router"]
