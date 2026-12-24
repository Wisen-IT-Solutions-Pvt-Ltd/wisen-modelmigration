"""REST API: authentication, project isolation, evaluation flow and reports."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import an_text, config, dataset, oa_text, rec, recordings

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from wisen_modelmigration.api.app import create_app  # noqa: E402
from wisen_modelmigration.platform import Platform  # noqa: E402
from wisen_modelmigration.settings import Settings  # noqa: E402
from wisen_modelmigration.storage.database import Database  # noqa: E402
from wisen_modelmigration.workers.queue import SyncQueue  # noqa: E402

SECRET = "s" * 48
PASSWORD = "correct horse battery staple"
CASES = [
    {"id": "c1", "input": "x", "expected_output": "billing", "match": "case_insensitive", "tags": ["a"]},
    {
        "id": "c2",
        "input": "x",
        "expected_output": "shipping",
        "match": "case_insensitive",
        "priority": "critical",
        "tags": ["b"],
    },
]


def _recordings(target_c2: str = "shipping") -> dict[str, Any]:
    entries = [
        rec("c1", "source", oa_text("billing")),
        rec("c1", "target", an_text("Billing")),
        rec("c2", "source", oa_text("shipping")),
        rec("c2", "target", an_text(target_c2)),
    ]
    return recordings(entries).model_dump(mode="json")


@pytest.fixture
def env(any_db_url: str) -> Any:
    settings = Settings.from_env(
        {}, secret_key=SECRET, database_url=any_db_url, env="test", rate_limit_per_minute=10_000
    )
    db = Database(any_db_url)
    db.upgrade()
    platform = Platform.create(settings, db=db, queue=object())
    platform.queue = SyncQueue(platform)
    app = create_app(settings, platform=platform)
    client = TestClient(app)
    acc = platform.accounts
    org = acc.create_organization("acme", "Acme")
    other_org = acc.create_organization("other", "Other")
    acc.create_project(org, "support", "Support")
    acc.create_project(other_org, "secret", "Secret")
    acc.create_user(org, "admin@acme.test", PASSWORD, org_role="org_admin")
    viewer = acc.create_user(org, "viewer@acme.test", PASSWORD)
    evaluator = acc.create_user(org, "eval@acme.test", PASSWORD)
    acc.create_user(other_org, "admin@other.test", PASSWORD, org_role="org_admin")
    project = acc.find_project(org, "support")
    assert project is not None
    acc.set_membership(project.id, viewer.id, "viewer")
    acc.set_membership(project.id, evaluator.id, "evaluator")
    yield client, platform
    db.dispose()


def login(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _setup_run(client: TestClient, headers: dict[str, str], target_c2: str = "shipping") -> dict[str, Any]:
    q = {"project": "support"}
    mig = client.post(
        "/api/v1/migrations", params=q, headers=headers, json={"config": config().model_dump(mode="json")}
    )
    assert mig.status_code == 201, mig.text
    ds = client.post(
        "/api/v1/datasets", params=q, headers=headers, json={"dataset": dataset(*CASES).model_dump(mode="json")}
    )
    assert ds.status_code == 201, ds.text
    body = {
        "migration_id": mig.json()["migration"]["migration_id"],
        "dataset_id": ds.json()["dataset"]["dataset_id"],
        "mode": "offline",
        "recordings": _recordings(target_c2),
    }
    ev = client.post("/api/v1/evaluations", params=q, headers=headers, json=body)
    assert ev.status_code == 202, ev.text
    return {"migration": mig.json(), "dataset": ds.json(), "evaluation": ev.json()}


def test_health_ready_and_openapi(env: Any) -> None:
    client, _ = env
    assert client.get("/api/v1/health").json()["status"] == "ok"
    ready = client.get("/api/v1/ready").json()
    assert ready["database"] == "ok" and ready["schema_revision"] == "0001"
    paths = client.get("/api/openapi.json").json()["paths"]
    for path in [
        "/api/v1/migrations",
        "/api/v1/evaluations/{run_id}/assess",
        "/api/v1/reports/{run_id}",
        "/api/v1/comparisons",
    ]:
        assert path in paths


def test_authentication_required_and_bad_credentials(env: Any) -> None:
    client, _ = env
    assert client.get("/api/v1/migrations", params={"project": "support"}).status_code == 401
    bad = client.get("/api/v1/migrations", params={"project": "support"}, headers={"Authorization": "Bearer wms_nope"})
    assert bad.status_code == 401 and bad.headers["WWW-Authenticate"] == "Bearer"
    assert (
        client.post("/api/v1/auth/login", json={"email": "admin@acme.test", "password": "wrong-password!"}).status_code
        == 401
    )


def test_full_offline_flow(env: Any) -> None:
    client, platform = env
    h = login(client, "eval@acme.test")
    q = {"project": "support"}
    setup = _setup_run(client, h)
    run_id = setup["evaluation"]["run_id"]
    assert setup["migration"]["compatibility"]["status"] in ("COMPATIBLE", "REQUIRES_ADAPTATION", "UNKNOWN")
    job = client.get(f"/api/v1/jobs/{setup['evaluation']['job_id']}", params=q, headers=h).json()
    assert job["status"] == "succeeded" and job["result_ref"] == run_id
    detail = client.get(f"/api/v1/evaluations/{run_id}", params=q, headers=h).json()
    assert detail["run"]["sealed"] and detail["metrics"]["target"]["pass_rate"] == 1.0
    results = client.get(
        f"/api/v1/evaluations/{run_id}/results", params=q | {"side": "target", "limit": 1}, headers=h
    ).json()
    assert results["total"] == 2 and len(results["items"]) == 1 and results["next_cursor"]
    assessed = client.post(
        f"/api/v1/evaluations/{run_id}/assess", params=q, headers=h, json={"policy": {"minimum_pass_rate": 0.9}}
    )
    assert assessed.status_code == 200 and assessed.json()["assessment"]["status"] in ("READY", "READY_WITH_WARNINGS")
    for fmt, marker in [
        ("markdown", "# wisen-modelmigration report"),
        ("html", "<!DOCTYPE html>"),
        ("junit", "<testsuites"),
        ("json", '"report"'),
    ]:
        r = client.get(f"/api/v1/reports/{run_id}", params=q | {"format": fmt}, headers=h)
        assert r.status_code == 200 and marker in r.text, fmt
        assert "default-src 'none'" in r.headers["content-security-policy"]
    cases = client.get(
        f"/api/v1/datasets/{setup['dataset']['dataset']['dataset_id']}/cases", params=q | {"tag": "b"}, headers=h
    ).json()
    assert [c["id"] for c in cases["items"]] == ["c2"]
    listing = client.get("/api/v1/migrations", params=q, headers=h).json()
    assert listing["items"][0]["latest_run"]["readiness"] in ("READY", "READY_WITH_WARNINGS")
    audit_actions = [a["action"] for a in platform.audit.list(platform.accounts.find_project(1, "support").id)]
    assert {"migration.create", "dataset.create", "evaluation.create", "evaluation.assess", "report.export"} <= set(
        audit_actions
    )


def test_comparison_and_approval(env: Any) -> None:
    client, _ = env
    admin = login(client, "admin@acme.test")
    q = {"project": "support"}
    first = _setup_run(client, admin)["evaluation"]["run_id"]
    second = _setup_run(client, admin, target_c2="billing")["evaluation"]["run_id"]
    cmp = client.post(
        "/api/v1/comparisons", params=q, headers=admin, json={"baseline_run_id": first, "candidate_run_id": second}
    )
    assert cmp.status_code == 202 and cmp.json()["status"] == "succeeded"
    comparison = client.get(f"/api/v1/comparisons/{cmp.json()['comparison_id']}", params=q, headers=admin).json()
    assert [r["case_id"] for r in comparison["result"]["regressions"]] == ["c2"]
    approval = client.post(f"/api/v1/evaluations/{first}/approve", params=q, headers=admin, json={"comment": "ship it"})
    assert approval.status_code == 200
    assessed = client.post(
        f"/api/v1/evaluations/{first}/assess",
        params=q,
        headers=admin,
        json={"policy": {"require_human_approval": True}},
    )
    assert assessed.json()["assessment"]["approvals"][0]["approved_by"] == "admin@acme.test"


def test_role_enforcement(env: Any) -> None:
    client, _ = env
    viewer = login(client, "viewer@acme.test")
    evaluator = login(client, "eval@acme.test")
    q = {"project": "support"}
    assert client.get("/api/v1/migrations", params=q, headers=viewer).status_code == 200
    denied = client.post(
        "/api/v1/migrations", params=q, headers=viewer, json={"config": config().model_dump(mode="json")}
    )
    assert denied.status_code == 403
    run_id = _setup_run(client, evaluator)["evaluation"]["run_id"]
    assert client.post(f"/api/v1/evaluations/{run_id}/approve", params=q, headers=evaluator, json={}).status_code == 403
    assert (
        client.patch("/api/v1/projects/support", headers=evaluator, json={"live_evaluations_enabled": True}).status_code
        == 403
    )
    assert client.post("/api/v1/projects", headers=evaluator, json={"slug": "new", "name": "New"}).status_code == 403


def test_cross_tenant_access_is_not_found(env: Any) -> None:
    client, _ = env
    acme = login(client, "eval@acme.test")
    other = login(client, "admin@other.test")
    run_id = _setup_run(client, acme)["evaluation"]["run_id"]
    assert client.get("/api/v1/migrations", params={"project": "secret"}, headers=acme).status_code == 404
    # the other organization cannot see acme's project or run, even by guessing IDs
    assert client.get(f"/api/v1/evaluations/{run_id}", params={"project": "support"}, headers=other).status_code == 404
    assert client.get(f"/api/v1/evaluations/{run_id}", params={"project": "secret"}, headers=other).status_code == 404
    assert client.get(f"/api/v1/reports/{run_id}", params={"project": "secret"}, headers=other).status_code == 404


def test_api_keys_are_scoped(env: Any) -> None:
    client, _ = env
    admin = login(client, "admin@acme.test")
    created = client.post("/api/v1/projects/support/api-keys", headers=admin, json={"name": "ci", "scopes": ["read"]})
    assert created.status_code == 201
    key = created.json()["key"]
    assert key.startswith("wmm_")
    kh = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/v1/migrations", headers=kh).status_code == 200
    assert client.get("/api/v1/migrations", params={"project": "secret"}, headers=kh).status_code == 404
    assert (
        client.post("/api/v1/migrations", headers=kh, json={"config": config().model_dump(mode="json")}).status_code
        == 403
    )
    listed = client.get("/api/v1/projects/support/api-keys", headers=admin).json()
    assert "key_hash" not in str(listed) and key not in str(listed)
    rotated = client.post(f"/api/v1/projects/support/api-keys/{created.json()['info']['id']}/rotate", headers=admin)
    assert rotated.status_code == 200 and rotated.json()["key"] != key
    assert (
        client.delete(f"/api/v1/projects/support/api-keys/{created.json()['info']['id']}", headers=admin).status_code
        == 204
    )
    assert client.get("/api/v1/migrations", headers=kh).status_code == 401


def test_live_evaluation_is_gated(env: Any) -> None:
    client, platform = env
    admin = login(client, "admin@acme.test")
    q = {"project": "support"}
    setup = _setup_run(client, admin)
    body = {
        "migration_id": setup["migration"]["migration"]["migration_id"],
        "dataset_id": setup["dataset"]["dataset"]["dataset_id"],
        "mode": "live",
        "budget_usd": "1.00",
    }
    disabled = client.post("/api/v1/evaluations", params=q, headers=admin, json=body)
    assert disabled.status_code == 403 and disabled.json()["error"]["code"] == "live_mode_not_authorized"
    assert "OPENAI_API_KEY" not in disabled.text


def test_validation_and_limits(env: Any) -> None:
    client, _ = env
    h = login(client, "eval@acme.test")
    q = {"project": "support"}
    bad = client.post(
        "/api/v1/datasets",
        params=q,
        headers=h,
        json={
            "dataset": {
                "name": "d",
                "cases": [{"id": "x", "input": "y", "assertions": [{"type": "regex", "pattern": "(a+)+"}]}],
            }
        },
    )
    assert bad.status_code == 422
    huge = client.post("/api/v1/datasets", params=q, headers={**h, "content-length": str(10**9)}, content=b"{}")
    assert huge.status_code == 413
    unknown = client.post("/api/v1/migrations", params=q, headers=h, json={"config": {"name": "x"}, "extra": 1})
    assert unknown.status_code == 422 and "Invalid request fields" in unknown.json()["error"]["message"]
    offline_without_recordings = client.post(
        "/api/v1/evaluations",
        params=q,
        headers=h,
        json={"migration_id": "mig_x", "dataset_id": "ds_x", "mode": "offline"},
    )
    assert offline_without_recordings.status_code == 404
