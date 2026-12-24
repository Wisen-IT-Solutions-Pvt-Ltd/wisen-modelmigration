"""Security tests: secrets, injection, unsafe inputs and unauthorized spending."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from helpers import FakeAnthropic, FakeOpenAI, always, an_text, config, dataset, live_env, oa_text, rec, recordings

from wisen_modelmigration import (
    MigrationRunner,
    ModelTarget,
    load_dataset,
    load_project,
    validate_dataset,
)
from wisen_modelmigration.exceptions import ConfigurationError, DatasetError, LiveModeNotAuthorizedError
from wisen_modelmigration.privacy import apply_capture, redact_text
from wisen_modelmigration.reports import render_html, render_json, render_markdown
from wisen_modelmigration.settings import Settings

FAKE_KEY = "sk-test-not-a-real-key-000000000000"


def test_api_keys_never_reach_reports_or_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    live_env(monkeypatch)
    caplog.set_level(logging.DEBUG)
    runner = MigrationRunner(
        config(),
        dataset({"id": "c1", "input": "x", "expected_output": "ok"}),
        adapters={"openai": FakeOpenAI(always(oa_text("ok"))), "anthropic": FakeAnthropic(always(an_text("ok")))},
        content_capture="full",
    )
    report = runner.run("live", budget_usd="1", allow_live=True)
    blob = (
        render_json(report)
        + render_markdown(report)
        + render_html(report)
        + caplog.text
        + runner.recordings_set().model_dump_json()
    )
    assert FAKE_KEY not in blob and "sk-ant-test" not in blob


def test_redaction_masks_secrets_and_personal_data() -> None:
    text = "key sk-proj-abcdefghijklmnop1234 mail a.b@example.com card 4111 1111 1111 1111 call +1 415-555-0100"
    out = redact_text(text)
    for leaked in ("sk-proj-abcdefghijklmnop1234", "a.b@example.com", "4111 1111 1111 1111", "415-555-0100"):
        assert leaked not in out
    assert "[REDACTED_API_KEY]" in out


def test_metadata_only_capture_drops_content() -> None:
    from wisen_modelmigration import NormalizedResponse, ToolCallRecord

    r = NormalizedResponse(
        provider="openai",
        model="m",
        case_id="c",
        side="source",
        outcome="completed",
        text="secret prompt echo",
        structured={"ssn": "123"},
        tool_calls=[ToolCallRecord(provider="openai", tool_name="t", arguments={"q": "private"})],
    )
    m = apply_capture(r, "metadata_only")
    assert "secret" not in m.model_dump_json() and "private" not in m.model_dump_json() and m.content_redacted


def test_credentials_in_project_file_rejected(tmp_path: Path) -> None:
    (tmp_path / "m.yaml").write_text(
        "name: x\nsource: {provider: openai, model: a,\n"
        "  request_parameters: {extra_headers: {authorization: 'Bearer abc'}}}\n"
        "target: {provider: openai, model: b}\n"
    )
    with pytest.raises(ConfigurationError):
        load_project(tmp_path / "m.yaml")
    with pytest.raises(ValueError):
        ModelTarget(provider="anthropic", model="m", request_parameters={"x-api-key": "k"})


def test_malicious_dataset_values_are_inert(tmp_path: Path) -> None:
    payloads = [
        "<script>alert(1)</script>",
        "'; DROP TABLE evaluation_runs; --",
        "{{7*7}} ${jndi:ldap://x}",
        "\u202eRTL override",
    ]
    cases = [{"id": f"m{i}", "input": p, "expected_output": p, "tags": [p[:20]]} for i, p in enumerate(payloads)]
    ds = dataset(*cases)
    entries = []
    for i, p in enumerate(payloads):
        entries += [rec(f"m{i}", "source", oa_text(p)), rec(f"m{i}", "target", an_text(p))]
    report = MigrationRunner(config(), ds, recordings=recordings(entries), content_capture="full").run("offline")
    assert report.source_summary.pass_rate == 1.0
    html = render_html(report)
    assert "<script>alert(1)</script>" not in html
    (tmp_path / "yaml_bomb.yaml").write_text("a: &a [x, x]\nb: &b [*a, *a]\n")
    with pytest.raises(DatasetError):
        load_dataset(tmp_path / "yaml_bomb.yaml")


def test_unsafe_custom_assertions_are_rejected() -> None:
    ds = dataset(
        {
            "id": "c",
            "input": "x",
            "assertions": [{"type": "custom", "name": "x", "source": "__import__('os').system('id')"}],
        }
    )
    problems = validate_dataset(ds)
    assert any("cannot embed code" in p.message for p in problems if p.severity == "error")
    with pytest.raises(DatasetError):
        MigrationRunner(config(), ds, recordings=recordings([])).run("offline")


def test_catastrophic_regex_rejected_before_execution() -> None:
    ds = dataset({"id": "c", "input": "x", "assertions": [{"type": "regex", "pattern": "^(a|a?)+$"}]})
    with pytest.raises(DatasetError):
        MigrationRunner(config(), ds, recordings=recordings([])).run("offline")


def test_unauthorized_live_evaluation_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    oa = FakeOpenAI(always(oa_text("ok")))
    an = FakeAnthropic(always(an_text("ok")))
    runner = MigrationRunner(config(), dataset({"id": "c1", "input": "x"}), adapters={"openai": oa, "anthropic": an})
    for kwargs in ({}, {"allow_live": True}, {"allow_live": True, "budget_usd": "0"}):
        with pytest.raises(LiveModeNotAuthorizedError):
            runner.run("live", **kwargs)
    assert oa.requests == [] and an.requests == []


def test_retries_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    from helpers import error

    live_env(monkeypatch)

    async def no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr("wisen_modelmigration.evaluation.runner.asyncio.sleep", no_sleep)
    ds = dataset(*[{"id": f"c{i}", "input": "x"} for i in range(20)])
    oa = FakeOpenAI(lambda _r: error("rate_limit", 429))
    an = FakeAnthropic(always(an_text("ok")))
    cfg = config()
    cfg.execution_limits.retry_budget = 5
    cfg.execution_limits.circuit_breaker_threshold = 1000
    report = MigrationRunner(cfg, ds, adapters={"openai": oa, "anthropic": an}).run(
        "live", budget_usd="5", allow_live=True
    )
    assert report.limits["retries"] <= 5
    assert len(oa.requests) <= 20 + 5


def test_production_settings_refuse_insecure_configuration() -> None:
    base = {"WMM_SECRET_KEY": "k" * 40, "WMM_ENV": "production", "WMM_DATABASE_URL": "postgresql://db/x"}
    Settings.from_env(base)
    for override in (
        {"WMM_DATABASE_URL": "sqlite:///x.db"},
        {"WMM_CORS_ORIGINS": "*"},
        {"WMM_SECRET_KEY": "change-me-" + "k" * 40},
        {"WMM_SECRET_KEY": "short"},
        {"WMM_ALLOW_LIVE_EVALUATIONS": "true"},
    ):
        with pytest.raises(ConfigurationError):
            Settings.from_env(base | override)
    with pytest.raises(ConfigurationError):
        Settings.from_env({})


def test_error_bodies_do_not_echo_input(sqlite_url: str) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from wisen_modelmigration.api.app import create_app
    from wisen_modelmigration.platform import Platform
    from wisen_modelmigration.storage.database import Database
    from wisen_modelmigration.workers.queue import SyncQueue

    settings = Settings.from_env({}, secret_key="q" * 40, database_url=sqlite_url, env="test")
    db = Database(sqlite_url)
    db.upgrade()
    platform = Platform.create(settings, db=db, queue=object())
    platform.queue = SyncQueue(platform)
    client = TestClient(create_app(settings, platform=platform))
    marker = "SECRET-PROMPT-MARKER-<script>"
    r = client.post("/api/v1/auth/login", json={"email": marker, "password": marker})
    assert marker not in r.text
    r2 = client.get("/api/v1/migrations", headers={"Authorization": f"Bearer {marker}"})
    assert r2.status_code == 401 and marker not in r2.text
    for _ in range(12):
        last = client.post("/api/v1/auth/login", json={"email": "x@y.z", "password": "wrong-password"})
    assert last.status_code == 429
    db.dispose()
    assert json.loads(r.text)["error"]["code"]
