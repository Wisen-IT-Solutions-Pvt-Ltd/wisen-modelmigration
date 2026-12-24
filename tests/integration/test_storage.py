"""Persistence on SQLite (always) and PostgreSQL (when WMM_TEST_POSTGRES_URL is set)."""

from __future__ import annotations

import threading
import uuid
from typing import Any

import pytest
from helpers import an_text, config, dataset, oa_text, rec, recordings
from sqlalchemy import inspect, select, text

from wisen_modelmigration import MigrationClient, MigrationPolicy, MigrationRunner
from wisen_modelmigration.evaluation.checkpoint import request_key
from wisen_modelmigration.exceptions import ConflictError, ImmutableRecordError, NotFoundError, ValidationError
from wisen_modelmigration.storage.database import Database
from wisen_modelmigration.storage.orm import EvaluationResultRow, EvaluationRunRow
from wisen_modelmigration.storage.repositories import AccountsRepository, DbCheckpoint, MigrationStore

SECRET = "x" * 40
CASES = [{"id": f"c{i}", "input": "x", "expected_output": "ok"} for i in range(5)]


def _entries() -> list[dict[str, Any]]:
    out = []
    for c in CASES:
        out += [rec(c["id"], "source", oa_text("ok")), rec(c["id"], "target", an_text("ok"))]
    return out


@pytest.fixture(params=["sqlite", "postgres"])
def db(request: pytest.FixtureRequest, sqlite_url: str) -> Any:
    if request.param == "sqlite":
        database = Database(sqlite_url)
    else:
        import os

        url = os.environ.get("WMM_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("WMM_TEST_POSTGRES_URL not set")
        database = Database(url)
        with database.engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    database.upgrade()
    yield database
    database.dispose()


def _project(db: Database, slug: str = "p1", org: str | None = None) -> int:
    accounts = AccountsRepository(db, SECRET)
    org_slug = org or "org-" + uuid.uuid4().hex[:6]
    org_id = accounts.get_organization_id(org_slug) or accounts.create_organization(org_slug, org_slug)
    return accounts.create_project(org_id, slug, slug).id


def _stored_run(db: Database, pid: int) -> tuple[MigrationStore, str, Any]:
    store = MigrationStore(db)
    cfg = config()
    mig = store.create_migration(pid, cfg)
    ds = dataset(*CASES)
    ds_info = store.save_dataset(pid, ds)
    run = store.create_run(pid, mig.migration_id, ds_info.dataset_id, mode="offline", params={}, created_by="test")
    report = MigrationRunner(cfg, ds, recordings=recordings(_entries()), run_id=run.run_id).run("offline")
    store.save_report(pid, run.run_id, report)
    return store, run.run_id, report


def test_migrations_create_full_schema(db: Database) -> None:
    tables = set(inspect(db.engine).get_table_names())
    expected = {
        "organizations",
        "projects",
        "users",
        "model_configs",
        "migrations",
        "datasets",
        "test_cases",
        "evaluation_policies",
        "evaluation_runs",
        "evaluation_results",
        "provider_responses",
        "tool_call_results",
        "comparison_reports",
        "readiness_assessments",
        "pricing_snapshots",
        "audit_logs",
        "jobs",
        "approvals",
    }
    assert expected <= tables
    assert db.current_revision() == "0001" and db.has_schema()


def test_report_storage_and_immutability(db: Database) -> None:
    pid = _project(db)
    store, run_id, report = _stored_run(db, pid)
    info = store.get_run(pid, run_id)
    assert info.sealed and info.digest == report.digest and info.status == "completed"
    assert store.get_report(pid, run_id).digest == report.digest
    assert store.save_report(pid, run_id, report).sealed  # idempotent re-save
    with pytest.raises(ImmutableRecordError):
        store.save_report(pid, run_id, report.model_copy(update={"digest": "sha256:other"}))
    with pytest.raises(ImmutableRecordError):
        with db.session() as s:
            row = s.execute(select(EvaluationRunRow).where(EvaluationRunRow.run_id == run_id)).scalar_one()
            row.status = "failed"
    with pytest.raises(ImmutableRecordError):
        with db.session() as s:
            res = s.execute(select(EvaluationResultRow).limit(1)).scalar_one()
            res.status = "PASS"
    with pytest.raises(ImmutableRecordError):
        store.mark_run_started(pid, run_id)


def test_results_pagination_and_filters(db: Database) -> None:
    pid = _project(db)
    store, run_id, _ = _stored_run(db, pid)
    page1 = store.list_results(pid, run_id, side="target", limit=2)
    assert len(page1.items) == 2 and page1.total == 5 and page1.next_cursor
    page2 = store.list_results(pid, run_id, side="target", limit=2, cursor=page1.next_cursor)
    page3 = store.list_results(pid, run_id, side="target", limit=2, cursor=page2.next_cursor)
    ids = [i["case_id"] for i in page1.items + page2.items + page3.items]
    assert sorted(ids) == [c["id"] for c in CASES] and page3.next_cursor is None
    assert store.list_results(pid, run_id, status="FAIL").total == 0
    runs = store.list_runs(pid)
    assert runs.items[0].run_id == run_id


def test_tenant_isolation(db: Database) -> None:
    p1 = _project(db, "p1")
    p2 = _project(db, "p2")
    store, run_id, _ = _stored_run(db, p1)
    with pytest.raises(NotFoundError):
        store.get_run(p2, run_id)
    with pytest.raises(NotFoundError):
        store.get_report(p2, run_id)
    assert store.list_runs(p2).items == []
    assert store.list_migrations(p2).items == []
    with pytest.raises(NotFoundError):
        store.list_results(p2, run_id)


def test_dataset_dedup_and_case_listing(db: Database) -> None:
    pid = _project(db)
    store = MigrationStore(db)
    ds = dataset(
        *[
            {
                "id": f"c{i}",
                "input": "x",
                "tags": ["even" if i % 2 == 0 else "odd"],
                "priority": "high" if i == 0 else "medium",
            }
            for i in range(5)
        ]
    )
    a = store.save_dataset(pid, ds)
    b = store.save_dataset(pid, ds)
    assert a.dataset_id == b.dataset_id
    info, loaded = store.get_dataset(pid, a.dataset_id)
    assert loaded.fingerprint() == ds.fingerprint() == info.fingerprint
    assert len(store.list_cases(pid, a.dataset_id, tag="even").items) == 3
    assert len(store.list_cases(pid, a.dataset_id, priority="high").items) == 1
    page = store.list_cases(pid, a.dataset_id, limit=2)
    assert len(page.items) == 2 and page.next_cursor == "1"


def test_pricing_versions_are_immutable(db: Database) -> None:
    pid = _project(db)
    store = MigrationStore(db)
    snapshot = config().pricing_snapshot
    store.save_pricing(pid, snapshot)
    store.save_pricing(pid, snapshot)
    changed = snapshot.model_copy(update={"source": "changed"})
    with pytest.raises(ConflictError):
        store.save_pricing(pid, changed)
    assert store.get_pricing(pid, snapshot.id).id == snapshot.id


def test_assessment_approval_and_comparison(db: Database) -> None:
    accounts = AccountsRepository(db, SECRET)
    org = accounts.create_organization("o", "o")
    pid = accounts.create_project(org, "p", "p").id
    user = accounts.create_user(org, "lead@example.com", "correct horse battery")
    store, run_id, report = _stored_run(db, pid)
    from wisen_modelmigration import assess_migration

    a = assess_migration(report, MigrationPolicy())
    store.save_assessment(pid, run_id, MigrationPolicy(), a, "test")
    assert store.list_assessments(pid, run_id)[0].status == a.status
    approval = store.add_approval(pid, run_id, user, "ok")
    assert approval.report_digest == report.digest
    with pytest.raises(ConflictError):
        store.add_approval(pid, run_id, user, "again")
    cid = store.save_comparison(
        pid, run_id, run_id, "target", {"baseline_run_id": run_id, "candidate_run_id": run_id, "regressions": []}, "t"
    )
    assert store.get_comparison(pid, cid)["comparison_id"] == cid
    assert store.list_comparisons(pid)[0]["regressions"] == 0


def test_unsealed_run_cannot_be_approved(db: Database) -> None:
    accounts = AccountsRepository(db, SECRET)
    org = accounts.create_organization("o2", "o2")
    pid = accounts.create_project(org, "p", "p").id
    user = accounts.create_user(org, "x@example.com", "correct horse battery")
    store = MigrationStore(db)
    mig = store.create_migration(pid, config())
    ds = store.save_dataset(pid, dataset(*CASES))
    run = store.create_run(pid, mig.migration_id, ds.dataset_id, mode="offline", params={}, created_by=None)
    with pytest.raises(ValidationError):
        store.add_approval(pid, run.run_id, user, None)


def test_db_checkpoint_ledger(db: Database) -> None:
    pid = _project(db)
    store = MigrationStore(db)
    mig = store.create_migration(pid, config())
    ds = store.save_dataset(pid, dataset(*CASES))
    run = store.create_run(pid, mig.migration_id, ds.dataset_id, mode="live", params={}, created_by=None)
    ck = DbCheckpoint(db, pid, run.run_id)
    key = f"{run.run_id}|{request_key('c0', 'source', 0)}"
    assert ck.get(key) is None and not ck.started(key)
    ck.mark_started(key)
    ck.mark_started(key)
    assert ck.started(key) and ck.get(key) is None
    from wisen_modelmigration import NormalizedResponse

    resp = NormalizedResponse(
        provider="openai",
        model="m",
        case_id="c0",
        side="source",
        outcome="completed",
        text="ok",
        provider_metadata={"estimated_cost": "0.001"},
    )
    ck.put(key, resp, {"case_id": "c0"})
    got = ck.get(key)
    assert got is not None and got[0].text == "ok" and got[1] == {"case_id": "c0"}
    assert str(ck.spent()).startswith("0.001")
    with pytest.raises(NotFoundError):
        DbCheckpoint(db, pid + 999, run.run_id)


def test_concurrent_run_persistence(db: Database) -> None:
    pid = _project(db)
    store = MigrationStore(db)
    cfg = config()
    mig = store.create_migration(pid, cfg)
    ds = dataset(*CASES)
    ds_info = store.save_dataset(pid, ds)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            run = store.create_run(
                pid, mig.migration_id, ds_info.dataset_id, mode="offline", params={}, created_by=None
            )
            report = MigrationRunner(cfg, ds, recordings=recordings(_entries()), run_id=run.run_id).run("offline")
            store.save_report(pid, run.run_id, report)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(store.list_runs(pid, limit=10).items) == 4


def test_retention_purge(db: Database) -> None:
    from datetime import timedelta

    from wisen_modelmigration.storage.orm import utcnow

    pid = _project(db)
    store, run_id, _ = _stored_run(db, pid)
    assert store.purge_expired(30) == 0
    assert store.purge_expired(30, now=utcnow() + timedelta(days=31)) == 1
    with pytest.raises(NotFoundError):
        store.get_run(pid, run_id)


def test_sdk_client_local_persistence(sqlite_url: str) -> None:
    cfg = config()
    with MigrationClient(project="support", storage=sqlite_url) as client:
        migration = client.add_migration(cfg)
        assert migration.migration_id
        report = migration.evaluate(dataset(*CASES), recordings=recordings(_entries()))
        assessment = migration.assess(report, MigrationPolicy(minimum_pass_rate=0.9))
        assert client.get_report(report.run_id).digest == report.digest
        assert client.list_runs()[0].latest_readiness == assessment.status.value
        assert client.list_migrations()[0].migration_id == migration.migration_id
        assert client.compare(report.run_id, report.run_id).regressions == []
        again = client.get_migration(migration.migration_id)
        assert again.config.fingerprint() == cfg.fingerprint()
    memory = MigrationClient()
    m = memory.create_migration("in-memory", cfg.source, cfg.target, request_policy=cfg.request_policy)
    assert m.migration_id is None and m.check().status
    with pytest.raises(RuntimeError):
        memory.list_runs()
