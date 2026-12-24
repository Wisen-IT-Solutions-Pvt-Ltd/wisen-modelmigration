"""Migrations, datasets, pricing, evaluations, assessments, comparisons and reports.

Every route resolves the project from the credential (API keys) or the ``project`` query
parameter (user sessions) and checks the required permission before touching data. Evaluations
and comparisons run in background jobs; request handlers never call providers.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import PlainTextResponse

from ...compatibility.analyzer import check_compatibility
from ...compatibility.prompts import assess_config_prompts
from ...datasets.validator import validate_dataset
from ...exceptions import NotFoundError, PayloadTooLargeError, ValidationError
from ...metrics.pricing import PricingSnapshot
from ...migration.assessment import assess_migration
from ...migration.comparison import key_metrics
from ...models.policies import MigrationPolicy
from ...platform import Platform, check_live_allowed
from ...providers.recorded import RecordingSet
from ...reports import render_html, render_json, render_junit, render_markdown
from ..auth import Permission, require_user
from ..deps import access, get_platform
from ..schemas import (
    ApproveRequest,
    AssessRequest,
    CreateComparisonRequest,
    CreateDatasetRequest,
    CreateEvaluationRequest,
    CreateMigrationRequest,
    PageResponse,
)

router = APIRouter(prefix="/api/v1")
P = Query(None, description="Project slug (required for user sessions; implied for API keys).")


def _page(page: Any) -> PageResponse:
    items = [i.model_dump(mode="json") if hasattr(i, "model_dump") else i for i in page.items]
    return PageResponse(items=items, next_cursor=page.next_cursor, total=page.total)


# ----------------------------------------------------------------------------- migrations


@router.post("/migrations", status_code=201, tags=["migrations"])
def create_migration(
    body: CreateMigrationRequest, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, Any]:
    acc = access(request, project, Permission.EVALUATE)
    info = platform.store.create_migration(acc.project.id, body.config, created_by=acc.principal.actor)
    if body.config.pricing_snapshot is not None:
        platform.store.save_pricing(acc.project.id, body.config.pricing_snapshot)
    platform.audit.record(acc.principal.actor, "migration.create", project_id=acc.project.id, target=info.migration_id)
    return {
        "migration": info.model_dump(mode="json"),
        "compatibility": check_compatibility(config=body.config).model_dump(mode="json"),
    }


@router.get("/migrations", response_model=PageResponse, tags=["migrations"])
def list_migrations(
    request: Request,
    project: str | None = P,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, pattern=r"^\d+$"),
    search: str | None = Query(None, max_length=200),
    platform: Platform = Depends(get_platform),
) -> PageResponse:
    acc = access(request, project, Permission.READ)
    return _page(platform.store.list_migrations(acc.project.id, limit=limit, cursor=cursor, search=search))


@router.get("/migrations/{migration_id}", tags=["migrations"])
def get_migration(
    migration_id: str, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, Any]:
    acc = access(request, project, Permission.READ)
    info, config = platform.store.get_migration(acc.project.id, migration_id)
    return {
        "migration": info.model_dump(mode="json"),
        "config": config.model_dump(mode="json"),
        "compatibility": check_compatibility(config=config).model_dump(mode="json"),
        "prompts": assess_config_prompts(config).model_dump(mode="json"),
    }


# ------------------------------------------------------------------------------- datasets


@router.post("/datasets", status_code=201, tags=["datasets"])
def create_dataset(
    body: CreateDatasetRequest, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, Any]:
    acc = access(request, project, Permission.EVALUATE)
    if len(body.dataset.cases) > platform.settings.max_cases_per_dataset:
        raise PayloadTooLargeError(f"datasets are limited to {platform.settings.max_cases_per_dataset} cases")
    problems = validate_dataset(body.dataset)
    errors = [p for p in problems if p.severity == "error" and "not registered" not in p.message]
    if errors:
        raise ValidationError("; ".join(f"{p.case_id or 'dataset'}: {p.message}" for p in errors[:5]))
    info = platform.store.save_dataset(acc.project.id, body.dataset)
    platform.audit.record(acc.principal.actor, "dataset.create", project_id=acc.project.id, target=info.dataset_id)
    return {"dataset": info.model_dump(mode="json"), "problems": [p.model_dump() for p in problems]}


@router.get("/datasets", response_model=PageResponse, tags=["datasets"])
def list_datasets(
    request: Request,
    project: str | None = P,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, pattern=r"^\d+$"),
    platform: Platform = Depends(get_platform),
) -> PageResponse:
    acc = access(request, project, Permission.READ)
    return _page(platform.store.list_datasets(acc.project.id, limit=limit, cursor=cursor))


@router.get("/datasets/{dataset_id}", tags=["datasets"])
def get_dataset(
    dataset_id: str, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, Any]:
    acc = access(request, project, Permission.READ)
    info, dataset = platform.store.get_dataset(acc.project.id, dataset_id)
    tags: dict[str, int] = {}
    priorities: dict[str, int] = {}
    for case in dataset.cases:
        priorities[case.priority] = priorities.get(case.priority, 0) + 1
        for tag in case.tags:
            tags[tag] = tags.get(tag, 0) + 1
    return {
        "dataset": info.model_dump(mode="json"),
        "tags": tags,
        "priorities": priorities,
        "problems": [p.model_dump() for p in validate_dataset(dataset)],
    }


@router.get("/datasets/{dataset_id}/cases", response_model=PageResponse, tags=["datasets"])
def list_cases(
    dataset_id: str,
    request: Request,
    project: str | None = P,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, pattern=r"^\d+$"),
    tag: str | None = Query(None, max_length=100),
    priority: str | None = Query(None, pattern=r"^(critical|high|medium|low)$"),
    platform: Platform = Depends(get_platform),
) -> PageResponse:
    acc = access(request, project, Permission.READ)
    return _page(
        platform.store.list_cases(acc.project.id, dataset_id, limit=limit, cursor=cursor, tag=tag, priority=priority)
    )


# -------------------------------------------------------------------------------- pricing


@router.post("/pricing", status_code=201, tags=["pricing"])
def create_pricing(
    body: PricingSnapshot, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, str]:
    acc = access(request, project, Permission.EVALUATE)
    platform.store.save_pricing(acc.project.id, body)
    platform.audit.record(
        acc.principal.actor, "pricing.create", project_id=acc.project.id, target=f"{body.id}@{body.version}"
    )
    return {"id": body.id, "version": body.version}


@router.get("/pricing", tags=["pricing"])
def list_pricing(
    request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> list[dict[str, Any]]:
    acc = access(request, project, Permission.READ)
    return platform.store.list_pricing(acc.project.id)


# ---------------------------------------------------------------------------- evaluations


@router.post("/evaluations", status_code=202, tags=["evaluations"])
def create_evaluation(
    body: CreateEvaluationRequest, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, Any]:
    acc = access(request, project, Permission.EVALUATE)
    pid = acc.project.id
    _, config = platform.store.get_migration(pid, body.migration_id)
    ds_info, _ = platform.store.get_dataset(pid, body.dataset_id)
    params: dict[str, Any] = {"mode": body.mode, "repetitions": body.repetitions, "max_requests": body.max_requests}
    if body.mode == "offline":
        if body.recordings is None:
            raise ValidationError("offline evaluations need 'recordings'")
        params["recordings"] = RecordingSet.model_validate(body.recordings).model_dump(mode="json")
    else:
        if body.recordings is not None:
            raise ValidationError("live evaluations do not take recordings")
        check_live_allowed(platform.settings, acc.project, body.budget_usd)
        if config.pricing_snapshot is None:
            raise ValidationError("the migration has no pricing snapshot; live spending cannot be bounded")
        params["budget_usd"] = str(body.budget_usd)
    run = platform.store.create_run(
        pid, body.migration_id, ds_info.dataset_id, mode=body.mode, params=params, created_by=acc.principal.actor
    )
    key = platform.jobs.idempotency_key("evaluation", run.run_id)
    job, _ = platform.jobs.create(
        pid,
        "evaluation",
        key,
        {"run_id": run.run_id},
        created_by=acc.principal.actor,
        max_attempts=platform.settings.job_max_attempts,
    )
    platform.store.set_run_job(pid, run.run_id, job.job_id)
    platform.audit.record(
        acc.principal.actor,
        "evaluation.create",
        project_id=pid,
        target=run.run_id,
        details={"mode": body.mode, "budget_usd": params.get("budget_usd"), "dataset_id": body.dataset_id},
    )
    platform.queue.enqueue(job.job_id)
    return {"run_id": run.run_id, "job_id": job.job_id, "status": platform.store.get_run(pid, run.run_id).status}


@router.get("/evaluations", response_model=PageResponse, tags=["evaluations"])
def list_evaluations(
    request: Request,
    project: str | None = P,
    migration_id: str | None = Query(None, max_length=64),
    status: str | None = Query(None, pattern=r"^(queued|running|completed|incomplete|cancelled|failed)$"),
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, pattern=r"^\d+$"),
    platform: Platform = Depends(get_platform),
) -> PageResponse:
    acc = access(request, project, Permission.READ)
    return _page(
        platform.store.list_runs(acc.project.id, migration_id=migration_id, status=status, limit=limit, cursor=cursor)
    )


@router.get("/evaluations/{run_id}", tags=["evaluations"])
def get_evaluation(
    run_id: str, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, Any]:
    acc = access(request, project, Permission.READ)
    run = platform.store.get_run(acc.project.id, run_id)
    out: dict[str, Any] = {
        "run": run.model_dump(mode="json"),
        "metrics": None,
        "compatibility": None,
        "warnings": [],
        "assessment": None,
    }
    if run.sealed:
        report = platform.store.get_report(acc.project.id, run_id)
        out["metrics"] = key_metrics(report)
        out["compatibility"] = report.compatibility.model_dump(mode="json") if report.compatibility else None
        out["warnings"] = report.warnings
        out["provenance"] = report.provenance.model_dump(mode="json")
        out["limits"] = report.limits
        assessments = platform.store.list_assessments(acc.project.id, run_id)
        out["assessment"] = assessments[0].model_dump(mode="json") if assessments else None
        out["approvals"] = [a.model_dump(mode="json") for a in platform.store.approvals(acc.project.id, run_id)]
    return out


@router.get("/evaluations/{run_id}/results", response_model=PageResponse, tags=["evaluations"])
def list_results(
    run_id: str,
    request: Request,
    project: str | None = P,
    side: str | None = Query(None, pattern=r"^(source|target)$"),
    status: str | None = Query(None, pattern=r"^(PASS|FAIL|ERROR|SKIPPED|INCONCLUSIVE)$"),
    classification: str | None = Query(
        None, pattern=r"^(both_pass|source_only_pass|target_only_pass|both_fail|incomplete)$"
    ),
    case_id: str | None = Query(None, max_length=128),
    critical: bool | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, pattern=r"^\d+$"),
    platform: Platform = Depends(get_platform),
) -> PageResponse:
    acc = access(request, project, Permission.READ)
    page = platform.store.list_results(
        acc.project.id,
        run_id,
        side=side,
        status=status,
        classification=classification,
        case_id=case_id,
        critical=critical,
        limit=limit,
        cursor=cursor,
    )
    return _page(page)


@router.post("/evaluations/{run_id}/assess", tags=["evaluations"])
def assess(
    run_id: str,
    body: AssessRequest,
    request: Request,
    project: str | None = P,
    platform: Platform = Depends(get_platform),
) -> dict[str, Any]:
    acc = access(request, project, Permission.EVALUATE)
    pid = acc.project.id
    run = platform.store.get_run(pid, run_id)
    if not run.sealed:
        raise ValidationError("the evaluation has not finished")
    report = platform.store.get_report(pid, run_id)
    policy = body.policy
    if policy is None:
        _, config = platform.store.get_migration(pid, run.migration_id)
        policy = config.evaluation_policy or MigrationPolicy()
    assessment = assess_migration(report, policy, approvals=platform.store.approvals(pid, run_id))
    assessment_id = platform.store.save_assessment(pid, run_id, policy, assessment, acc.principal.actor)
    platform.audit.record(
        acc.principal.actor,
        "evaluation.assess",
        project_id=pid,
        target=run_id,
        details={"status": assessment.status.value},
    )
    return {"assessment_id": assessment_id, "assessment": assessment.model_dump(mode="json")}


@router.post("/evaluations/{run_id}/approve", tags=["evaluations"])
def approve(
    run_id: str,
    body: ApproveRequest,
    request: Request,
    project: str | None = P,
    platform: Platform = Depends(get_platform),
) -> dict[str, Any]:
    acc = access(request, project, Permission.MANAGE_PROJECT)
    user = require_user(acc.principal)
    approval = platform.store.add_approval(acc.project.id, run_id, user, body.comment)
    platform.audit.record(acc.principal.actor, "evaluation.approve", project_id=acc.project.id, target=run_id)
    return approval.model_dump(mode="json")


# ---------------------------------------------------------------------------- comparisons


@router.post("/comparisons", status_code=202, tags=["comparisons"])
def create_comparison(
    body: CreateComparisonRequest, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, Any]:
    acc = access(request, project, Permission.EVALUATE)
    pid = acc.project.id
    for rid in (body.baseline_run_id, body.candidate_run_id):
        if not platform.store.get_run(pid, rid).sealed:
            raise ValidationError(f"run {rid} has not finished")
    key = platform.jobs.idempotency_key(
        "comparison", body.baseline_run_id, body.candidate_run_id, body.side, str(body.allow_dataset_change)
    )
    params = body.model_dump() | {"actor": acc.principal.actor}
    job, _ = platform.jobs.create(pid, "comparison", key, params, created_by=acc.principal.actor)
    platform.queue.enqueue(job.job_id)
    job = platform.jobs.get(job.job_id, pid)
    return {"job_id": job.job_id, "status": job.status, "comparison_id": job.result_ref}


@router.get("/comparisons", tags=["comparisons"])
def list_comparisons(
    request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> list[dict[str, Any]]:
    acc = access(request, project, Permission.READ)
    return platform.store.list_comparisons(acc.project.id)


@router.get("/comparisons/{comparison_id}", tags=["comparisons"])
def get_comparison(
    comparison_id: str, request: Request, project: str | None = P, platform: Platform = Depends(get_platform)
) -> dict[str, Any]:
    acc = access(request, project, Permission.READ)
    return platform.store.get_comparison(acc.project.id, comparison_id)


# -------------------------------------------------------------------------------- reports

_MEDIA = {
    "json": "application/json",
    "markdown": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "junit": "application/xml",
}


@router.get("/reports/{run_id}", tags=["reports"], response_class=PlainTextResponse)
def get_report(
    run_id: str,
    request: Request,
    project: str | None = P,
    format: str = Query("json", pattern=r"^(json|markdown|html|junit)$"),
    download: bool = Query(False),
    platform: Platform = Depends(get_platform),
) -> Response:
    acc = access(request, project, Permission.READ)
    run = platform.store.get_run(acc.project.id, run_id)
    if not run.sealed:
        raise NotFoundError("the report is not available until the evaluation finishes")
    report = platform.store.get_report(acc.project.id, run_id)
    assessments = platform.store.list_assessments(acc.project.id, run_id)
    assessment = assessments[0] if assessments else None
    renderer = {"json": render_json, "markdown": render_markdown, "html": render_html, "junit": render_junit}[format]
    headers = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"}
    if download:
        ext = {"json": "json", "markdown": "md", "html": "html", "junit": "xml"}[format]
        headers["Content-Disposition"] = f'attachment; filename="{run_id}.{ext}"'
    platform.audit.record(
        acc.principal.actor, "report.export", project_id=acc.project.id, target=run_id, details={"format": format}
    )
    return Response(content=renderer(report, assessment), media_type=_MEDIA[format], headers=headers)


__all__ = ["router"]
