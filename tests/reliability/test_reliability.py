"""Reliability: timeouts, rate limiting, interruptions, partial results and bad pricing."""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from helpers import FakeAnthropic, FakeOpenAI, always, an_text, config, dataset, error, live_env, oa_text

from wisen_modelmigration import ExecutionLimits, JsonlCheckpoint, MigrationRunner, PricingSnapshot
from wisen_modelmigration.evaluation.budget import SpendGuard, input_token_bound, worst_case_cost
from wisen_modelmigration.exceptions import BudgetExceededError, ConfigurationError

CASE = {"id": "c1", "input": "x", "expected_output": "ok"}


async def _no_sleep(_s: float) -> None:
    return None


def test_timeouts_keep_their_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    monkeypatch.setattr("wisen_modelmigration.evaluation.runner.asyncio.sleep", _no_sleep)
    runner = MigrationRunner(
        config(),
        dataset(CASE),
        adapters={"openai": FakeOpenAI(lambda _r: error("timeout")), "anthropic": FakeAnthropic(always(an_text("ok")))},
    )
    report = runner.run("live", budget_usd="5", allow_live=True)
    src = report.results[0].source
    assert src.response.error is not None and src.response.error.kind == "timeout"
    assert report.source_summary.timeout_rate == 1.0
    # three timed-out attempts may have been billed: their worst-case reservations stay counted
    assert Decimal(report.limits["spent_estimate_usd"]) > Decimal("0")


def test_rate_limit_spacing(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    ds = dataset(*[{**CASE, "id": f"c{i}"} for i in range(3)])
    cfg = config(execution_limits=ExecutionLimits(requests_per_minute={"openai": 600, "anthropic": 600}, concurrency=4))
    runner = MigrationRunner(
        cfg,
        ds,
        adapters={"openai": FakeOpenAI(always(oa_text("ok"))), "anthropic": FakeAnthropic(always(an_text("ok")))},
    )
    started = time.perf_counter()
    runner.run("live", budget_usd="5", allow_live=True)
    assert time.perf_counter() - started >= 0.18  # 3 requests per provider at 10/s


def test_interrupted_run_resumes_from_checkpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    live_env(monkeypatch)
    ds = dataset(*[{**CASE, "id": f"c{i}"} for i in range(3)])
    ckpt = tmp_path / "c.jsonl"
    calls = {"n": 0}

    def crash_on_third(_r: dict[str, Any]) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise KeyboardInterrupt
        return oa_text("ok")

    cfg = config(execution_limits=ExecutionLimits(concurrency=1, order="source_first"))
    first = MigrationRunner(
        cfg,
        ds,
        adapters={"openai": FakeOpenAI(crash_on_third), "anthropic": FakeAnthropic(always(an_text("ok")))},
        checkpoint=JsonlCheckpoint(ckpt),
        run_id="r1",
    )
    with pytest.raises(KeyboardInterrupt):
        first.run("live", budget_usd="5", allow_live=True)
    oa = FakeOpenAI(always(oa_text("ok")))
    an = FakeAnthropic(always(an_text("ok")))
    second = MigrationRunner(
        cfg, ds, adapters={"openai": oa, "anthropic": an}, checkpoint=JsonlCheckpoint(ckpt), run_id="r1"
    )
    report = second.run("live", budget_usd="5", allow_live=True)
    assert report.status == "completed"
    assert len(oa.requests) == 1  # only the interrupted request is sent again
    assert any("may have been billed" in w for w in report.warnings)


def test_torn_checkpoint_line_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    path.write_text('{"event": "started", "key": "a"}\n{"event": "done", "key": "a", "resp', encoding="utf-8")
    ck = JsonlCheckpoint(path)
    assert ck.started("a") and ck.get("a") is None


def test_invalid_pricing_snapshot_is_rejected() -> None:
    with pytest.raises(ValueError):
        PricingSnapshot.model_validate({"id": "x", "models": {"openai:m": {"input_per_million": "abc"}}})
    incomplete = PricingSnapshot.model_validate({"id": "x", "models": {"openai:src-model": {"input_per_million": "1"}}})
    guard = SpendGuard(
        budget_usd=Decimal(1), max_requests=None, max_total_tokens=None, retry_budget=0, pricing=incomplete
    )
    with pytest.raises(ConfigurationError):
        guard.require_pricing([config().source])


def test_worst_case_cost_bounds_input_and_output() -> None:
    price = config().pricing_snapshot.price_for("openai", "src-model")
    request = {"model": "m", "input": "x" * 1000, "max_output_tokens": 100}
    bound = input_token_bound(request)
    assert bound >= 1000
    cost = worst_case_cost(request, "openai", price)
    assert cost == (Decimal(bound) * 2 + Decimal(100) * 8) / Decimal(1_000_000)
    with pytest.raises(ConfigurationError):
        worst_case_cost({"model": "m", "input": "x"}, "openai", price)


async def test_spend_guard_settles_and_stops() -> None:
    target = config().source
    guard = SpendGuard(
        budget_usd=Decimal("0.01"),
        max_requests=10,
        max_total_tokens=None,
        retry_budget=1,
        pricing=config().pricing_snapshot,
    )
    request = {"model": "m", "input": "x", "max_output_tokens": 100}
    reservation = await guard.reserve(target, request, is_retry=False)
    assert guard.state.reserved == reservation
    from wisen_modelmigration import UsageRecord

    cost = await guard.settle(
        target,
        reservation,
        UsageRecord(provider="openai", input_tokens=10, uncached_input_tokens=10, output_tokens=5, total_tokens=15),
    )
    assert cost == Decimal("0.000060") and guard.state.reserved == 0 and guard.state.tokens == 15
    await guard.reserve(target, request, is_retry=True)
    with pytest.raises(BudgetExceededError):
        await guard.reserve(target, request, is_retry=True)  # retry budget of 1 used
    big = {"model": "m", "input": "x" * 20000, "max_output_tokens": 100000}
    with pytest.raises(BudgetExceededError):
        await guard.reserve(target, big, is_retry=False)
    with pytest.raises(BudgetExceededError):
        await guard.reserve(target, request, is_retry=False)  # stopped stays stopped


def test_partial_results_are_kept() -> None:
    from helpers import rec, recordings

    ds = dataset(CASE, {**CASE, "id": "c2"})
    report = MigrationRunner(
        config(), ds, recordings=recordings([rec("c1", "source", oa_text("ok")), rec("c1", "target", an_text("ok"))])
    ).run("offline")
    assert len(report.results) == 2 and report.status == "incomplete"
    assert report.results[0].classification == "both_pass"


def test_database_unavailable_reports_not_ready(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from wisen_modelmigration.api.app import create_app
    from wisen_modelmigration.platform import Platform
    from wisen_modelmigration.settings import Settings
    from wisen_modelmigration.storage.database import Database
    from wisen_modelmigration.workers.queue import SyncQueue

    url = f"sqlite:///{(tmp_path / 'never-migrated.db').as_posix()}"
    settings = Settings.from_env({}, secret_key="r" * 40, database_url=url, env="test")
    db = Database(url)
    platform = Platform.create(settings, db=db, queue=object())
    platform.queue = SyncQueue(platform)
    client = TestClient(create_app(settings, platform=platform))
    r = client.get("/api/v1/ready")
    assert r.status_code == 503 and r.json()["database"] == "not_migrated"
    db.dispose()
