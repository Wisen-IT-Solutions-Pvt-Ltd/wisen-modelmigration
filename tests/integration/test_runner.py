"""Paired evaluation runner: offline replay and live execution with scripted fake providers."""

from __future__ import annotations

import copy
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    BUDGET,
    FakeAnthropic,
    FakeOpenAI,
    always,
    an_text,
    config,
    dataset,
    error,
    fixture,
    live_env,
    oa_text,
    rec,
    recordings,
)

from wisen_modelmigration import (
    EvaluationStatus,
    ExecutionLimits,
    JsonlCheckpoint,
    MigrationRunner,
    RecordingSet,
    RequestPolicy,
    ToolDefinition,
    verify,
)
from wisen_modelmigration.exceptions import (
    ConfigurationError,
    DatasetError,
    LiveModeNotAuthorizedError,
    MissingCredentialsError,
)

S = EvaluationStatus
CASE = {"id": "c1", "input": "Classify", "expected_output": "billing", "match": "case_insensitive"}


def offline(cfg: Any, ds: Any, entries: list[dict[str, Any]], **kw: Any) -> Any:
    return MigrationRunner(cfg, ds, recordings=recordings(entries), **kw).run("offline")


# ---------------------------------------------------------------------------- offline


@pytest.mark.parametrize(
    ("src", "tgt", "classification"),
    [
        ("billing", "Billing", "both_pass"),
        ("billing", "shipping", "source_only_pass"),
        ("shipping", "billing", "target_only_pass"),
        ("shipping", "account", "both_fail"),
    ],
)
def test_pair_classification(src: str, tgt: str, classification: str) -> None:
    report = offline(config(), dataset(CASE), [rec("c1", "source", oa_text(src)), rec("c1", "target", an_text(tgt))])
    pair = report.results[0]
    assert pair.classification == classification
    assert report.status == "completed" and verify(report)


def test_both_error_and_missing_recordings_are_incomplete() -> None:
    ds = dataset(CASE, {"id": "c2", "input": "x", "expected_output": "y"})
    entries = [
        rec("c1", "source", error={"kind": "rate_limit", "status_code": 429}),
        rec("c1", "target", error={"kind": "server", "status_code": 500}),
        rec("c2", "source", oa_text("y")),
    ]
    report = offline(config(), ds, entries)
    by_id = {p.case_id: p for p in report.results}
    assert by_id["c1"].source.status == S.ERROR and by_id["c1"].source.failure_domain == "provider"
    assert by_id["c1"].classification == "incomplete"
    assert by_id["c2"].target.status == S.SKIPPED and by_id["c2"].target.response.skip_reason == "no recorded response"
    assert report.status == "incomplete"
    assert report.target_summary.provider_errors == 1 and report.target_summary.skipped == 1
    assert report.target_summary.pass_rate is None  # no verdicts: never reported as 0% or 100%


def test_provider_mismatch_in_recording_is_skipped() -> None:
    bad = rec("c1", "target", an_text("billing")) | {"provider": "openai"}
    report = offline(config(), dataset(CASE), [rec("c1", "source", oa_text("billing")), bad])
    assert report.results[0].target.response.skip_reason.startswith("recording is for openai")


def test_offline_requires_recordings() -> None:
    with pytest.raises(ConfigurationError):
        MigrationRunner(config(), dataset(CASE)).run("offline")


def test_invalid_dataset_blocks_before_running() -> None:
    ds = dataset({"id": "c1", "input": "x", "assertions": [{"type": "regex", "pattern": "(a+)+"}]})
    with pytest.raises(DatasetError):
        offline(config(), ds, [])


def test_repetitions_and_per_case_rates() -> None:
    entries = []
    for rep, (s, t) in enumerate([("billing", "billing"), ("billing", "other"), ("billing", "billing")]):
        entries += [rec("c1", "source", oa_text(s), rep=rep), rec("c1", "target", an_text(t), rep=rep)]
    report = MigrationRunner(config(), dataset(CASE), recordings=recordings(entries)).run("offline", repetitions=3)
    assert len(report.results) == 3
    assert report.target_summary.per_case_pass_rates == {"c1": pytest.approx(2 / 3)}
    assert report.source_summary.pass_rate == 1.0
    assert report.provenance.repetitions == 3


def test_multi_round_tool_fixture_flow() -> None:
    tool = ToolDefinition(
        name="get_order_status",
        parameters={"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
    )
    cfg = config(request_policy=RequestPolicy(tools=[tool], max_output_tokens=100))
    case = {
        "id": "t1",
        "input": "status of demo-123?",
        "expected_tool_calls": [{"name": "get_order_status", "arguments": {"order_id": "demo-123"}}],
        "tool_fixtures": [
            {"tool": "get_order_status", "arguments": {"order_id": "demo-123"}, "result": {"status": "shipped"}}
        ],
        "expected_keywords": ["shipped"],
    }
    entries = [
        rec("t1", "source", rounds=[fixture("openai/function_call.json"), oa_text("It shipped.")]),
        rec("t1", "target", rounds=[fixture("anthropic/tool_use.json"), an_text("Order shipped!")]),
    ]
    report = offline(cfg, dataset(case), entries)
    pair = report.results[0]
    for side in (pair.source, pair.target):
        assert side.status == S.PASS, side.evaluations
        assert side.response.tool_rounds == 1 and side.response.tool_calls[0].fixture_matched is True
        assert side.tool_conformant is True
    usage = pair.source.response.usage
    assert usage is not None and usage.input_tokens == 210 + 100  # summed over both rounds
    assert report.target_summary.tool_pass_rate == 1.0


def test_unmatched_fixture_stops_with_tool_handoff() -> None:
    tool = ToolDefinition(name="get_order_status")
    cfg = config(request_policy=RequestPolicy(tools=[tool], max_output_tokens=100))
    case = {
        "id": "t1",
        "input": "x",
        "tool_fixtures": [{"tool": "get_order_status", "arguments": {"order_id": "other"}, "result": 1}],
        "expected_tool_calls": [{"name": "get_order_status"}],
    }
    entries = [
        rec("t1", "source", rounds=[fixture("openai/function_call.json"), oa_text("x")]),
        rec("t1", "target", fixture("anthropic/tool_use.json")),
    ]
    report = offline(cfg, dataset(case), entries)
    assert report.results[0].source.response.outcome == "tool_handoff"
    assert report.results[0].source.response.tool_calls[0].fixture_matched is False
    assert any("unused tool rounds" in w for w in report.warnings)


def test_content_capture_levels() -> None:
    entries = [
        rec("c1", "source", oa_text("billing contact me at jane@example.com")),
        rec("c1", "target", an_text("Billing")),
    ]
    case = {"id": "c1", "input": "x", "expected_keywords": ["billing"]}
    full = offline(config(), dataset(case), entries, content_capture="full")
    assert "jane@example.com" in full.results[0].source.response.text
    redacted = offline(config(), dataset(case), entries)
    assert "jane@example.com" not in redacted.model_dump_json() and redacted.results[0].source.response.content_redacted
    meta = offline(config(), dataset(case), entries, content_capture="metadata_only")
    assert meta.results[0].source.response.text is None and meta.results[0].source.status == S.PASS
    with pytest.raises(ConfigurationError):
        MigrationRunner(config(), dataset(case), content_capture="everything")  # type: ignore[arg-type]


def test_report_seal_detects_tampering() -> None:
    report = offline(
        config(), dataset(CASE), [rec("c1", "source", oa_text("billing")), rec("c1", "target", an_text("billing"))]
    )
    assert verify(report)
    tampered = report.model_copy(update={"migration_name": "edited"})
    assert not verify(tampered)


def test_alternating_execution_order_recorded() -> None:
    ds = dataset(CASE, {**CASE, "id": "c2"})
    entries = [
        rec(c, s, oa_text("billing") if s == "source" else an_text("billing"))
        for c in ("c1", "c2")
        for s in ("source", "target")
    ]
    report = MigrationRunner(
        config(execution_limits=ExecutionLimits(order="alternating")), ds, recordings=recordings(entries)
    ).run("offline")
    assert report.provenance.execution_order == "alternating"
    idx = {(p.case_id, s.side): s.response.execution_index for p in report.results for s in (p.source, p.target)}
    assert all(v is not None for v in idx.values())


def test_recordings_file_round_trip(tmp_path: Path) -> None:
    rs = recordings([rec("c1", "source", oa_text("billing")), rec("c1", "target", an_text("billing"))])
    rs.save(tmp_path / "r.json")
    loaded = RecordingSet.load(tmp_path / "r.json")
    assert loaded.fingerprint() == rs.fingerprint()
    report = MigrationRunner(config(), dataset(CASE), recordings=tmp_path / "r.json").run("offline")
    assert report.provenance.recordings_fingerprint == rs.fingerprint()
    with pytest.raises(ValueError):
        RecordingSet.model_validate({"entries": [rec("c1", "source", oa_text("a")), rec("c1", "source", oa_text("b"))]})


# -------------------------------------------------------------------------------- live


def live_runner(
    source_script: Any, target_script: Any, ds: Any = None, cfg: Any = None, **kw: Any
) -> tuple[MigrationRunner, FakeOpenAI, FakeAnthropic]:
    oa, an = FakeOpenAI(source_script), FakeAnthropic(target_script)
    runner = MigrationRunner(cfg or config(), ds or dataset(CASE), adapters={"openai": oa, "anthropic": an}, **kw)
    return runner, oa, an


def test_live_requires_explicit_authorization(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    runner, oa, _ = live_runner(always(oa_text("billing")), always(an_text("billing")))
    with pytest.raises(LiveModeNotAuthorizedError):
        runner.run("live", budget_usd=BUDGET)
    with pytest.raises(LiveModeNotAuthorizedError):
        runner.run("live", allow_live=True)
    assert oa.requests == []


def test_live_requires_credentials_and_pricing(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, oa, _ = live_runner(always(oa_text("billing")), always(an_text("billing")))
    with pytest.raises(MissingCredentialsError):
        runner.run("live", budget_usd=BUDGET, allow_live=True)
    live_env(monkeypatch)
    runner2, oa2, _ = live_runner(
        always(oa_text("billing")), always(an_text("billing")), cfg=config(pricing_snapshot=None)
    )
    with pytest.raises(ConfigurationError, match="pricing"):
        runner2.run("live", budget_usd=BUDGET, allow_live=True)
    assert oa.requests == [] and oa2.requests == []


def test_live_requires_output_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    cfg = config(request_policy=RequestPolicy(), target=config().source)  # openai -> openai without a limit
    runner, oa, _ = live_runner(always(oa_text("billing")), always(an_text("billing")), cfg=cfg)
    with pytest.raises(ConfigurationError, match="max_output_tokens"):
        runner.run("live", budget_usd=BUDGET, allow_live=True)
    assert oa.requests == []


def test_live_happy_path_records_cost_and_recordings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    live_env(monkeypatch)
    runner, oa, an = live_runner(
        always(oa_text("billing", inp=1000, out=100)), always(an_text("Billing", inp=1000, out=100))
    )
    report = runner.run("live", budget_usd=BUDGET, allow_live=True)
    assert report.status == "completed" and report.results[0].classification == "both_pass"
    assert len(oa.requests) == 1 and len(an.requests) == 1
    assert oa.requests[0]["store"] is False and "temperature" not in an.requests[0]
    assert Decimal(report.limits["spent_estimate_usd"]) == Decimal("0.002800") + Decimal("0.004500")
    assert report.limits["requests_sent"] == 2
    rs = runner.recordings_set()
    rs.save(tmp_path / "rec.json")
    replay = MigrationRunner(config(), dataset(CASE), recordings=tmp_path / "rec.json").run("offline")
    assert replay.results[0].classification == "both_pass"
    assert replay.target_summary.usage.output_tokens == report.target_summary.usage.output_tokens


def test_budget_exhaustion_stops_before_overspending(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    ds = dataset(*[{**CASE, "id": f"c{i}"} for i in range(10)])
    runner, oa, an = live_runner(always(oa_text("billing")), always(an_text("billing")), ds=ds)
    # each request may cost up to (~bytes + 256) * rate + 200 * output rate; 0.01 USD allows only a few
    report = runner.run("live", budget_usd=Decimal("0.01"), allow_live=True)
    assert report.status == "incomplete"
    assert "budget" in (report.stop_reason or "")
    spent = Decimal(report.limits["spent_estimate_usd"])
    assert spent <= Decimal("0.01")
    skipped = [s for p in report.results for s in (p.source, p.target) if s.status == S.SKIPPED]
    assert skipped and all(
        "limit reached" in (s.response.skip_reason or "") or "stopped" in (s.response.skip_reason or "")
        for s in skipped
    )
    assert len(oa.requests) + len(an.requests) == report.limits["requests_sent"] < 20


def test_max_requests_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    ds = dataset(*[{**CASE, "id": f"c{i}"} for i in range(5)])
    runner, oa, an = live_runner(always(oa_text("billing")), always(an_text("billing")), ds=ds)
    report = runner.run("live", budget_usd=BUDGET, max_requests=3, allow_live=True)
    assert len(oa.requests) + len(an.requests) == 3
    assert report.status == "incomplete" and "request limit" in (report.stop_reason or "")


def test_transient_errors_are_retried_within_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    monkeypatch.setattr("wisen_modelmigration.evaluation.runner.asyncio.sleep", _no_sleep)
    calls = {"n": 0}

    def flaky(_req: dict[str, Any]) -> Any:
        calls["n"] += 1
        return error("rate_limit", 429, retry_after=0.01) if calls["n"] == 1 else oa_text("billing")

    runner, oa, _ = live_runner(flaky, always(an_text("billing")))
    report = runner.run("live", budget_usd=BUDGET, allow_live=True)
    src = report.results[0].source
    assert src.status == S.PASS and src.response.attempts == 2
    assert report.source_summary.retries == 1 and report.limits["retries"] == 1


async def _no_sleep(_seconds: float) -> None:
    return None


def test_retry_exhaustion_is_a_provider_error_not_a_quality_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    monkeypatch.setattr("wisen_modelmigration.evaluation.runner.asyncio.sleep", _no_sleep)
    runner, oa, _ = live_runner(lambda _r: error("server", 500), always(an_text("billing")))
    report = runner.run("live", budget_usd=BUDGET, allow_live=True)
    src = report.results[0].source
    assert src.status == S.ERROR and src.failure_domain == "provider"
    assert src.response.attempts == 3 and len(oa.requests) == 3  # 1 + max_retries (2)
    assert report.source_summary.pass_rate is None and report.source_summary.error_rate == 1.0


def test_non_retryable_and_fatal_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    ds = dataset(CASE, {**CASE, "id": "c2"}, {**CASE, "id": "c3"})
    runner, oa, an = live_runner(
        always(oa_text("billing")),
        lambda _r: error("authentication", 401),
        ds=ds,
        cfg=config(execution_limits=ExecutionLimits(concurrency=1, order="source_first")),
    )
    report = runner.run("live", budget_usd=BUDGET, allow_live=True)
    assert report.status == "failed" and "authentication" in (report.stop_reason or "")
    assert len(an.requests) == 1  # no retries for auth errors, and the run stops
    reasons = [p.target.response.skip_reason for p in report.results if p.target.status == S.SKIPPED]
    assert reasons and all("run stopped" in (r or "") for r in reasons)


def test_circuit_breaker_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    monkeypatch.setattr("wisen_modelmigration.evaluation.runner.asyncio.sleep", _no_sleep)
    ds = dataset(*[{**CASE, "id": f"c{i}"} for i in range(6)])
    cfg = config(execution_limits=ExecutionLimits(concurrency=1, circuit_breaker_threshold=2, order="source_first"))
    cfg.target.max_retries = 0
    runner, _, an = live_runner(always(oa_text("billing")), lambda _r: error("invalid_request", 400), ds=ds, cfg=cfg)
    report = runner.run("live", budget_usd=BUDGET, allow_live=True)
    assert len(an.requests) == 2
    assert sum(1 for p in report.results if "circuit breaker" in (p.target.response.skip_reason or "")) == 4


def test_cancellation_stops_new_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    ds = dataset(*[{**CASE, "id": f"c{i}"} for i in range(4)])
    event = threading.Event()

    def cancel_after_first(_r: dict[str, Any]) -> Any:
        event.set()
        return oa_text("billing")

    cfg = config(execution_limits=ExecutionLimits(concurrency=1, order="source_first"))
    runner, oa, an = live_runner(cancel_after_first, always(an_text("billing")), ds=ds, cfg=cfg)
    report = runner.run("live", budget_usd=BUDGET, allow_live=True, cancel=event)
    assert report.status == "cancelled"
    assert len(oa.requests) == 1 and len(an.requests) == 0


def test_checkpoint_resume_does_not_repeat_paid_requests(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    live_env(monkeypatch)
    ds = dataset(CASE, {**CASE, "id": "c2"})
    ckpt = tmp_path / "ckpt.jsonl"
    cfg = config(execution_limits=ExecutionLimits(concurrency=1, order="source_first"))

    def fail_target_c2(req: dict[str, Any]) -> Any:
        text = str(req["messages"])
        return error("authentication", 401) if "c2" in text else an_text("billing")

    ds2 = dataset({**CASE, "input": "Classify c1"}, {**CASE, "id": "c2", "input": "Classify c2"})
    first, oa1, an1 = live_runner(
        always(oa_text("billing")),
        fail_target_c2,
        ds=ds2,
        cfg=cfg,
        checkpoint=JsonlCheckpoint(ckpt),
        run_id="run_resume",
    )
    r1 = first.run("live", budget_usd=BUDGET, allow_live=True)
    assert r1.status == "failed"
    sent_before = len(oa1.requests) + len(an1.requests)

    second, oa2, an2 = live_runner(
        always(oa_text("billing")),
        always(an_text("billing")),
        ds=ds2,
        cfg=cfg,
        checkpoint=JsonlCheckpoint(ckpt),
        run_id="run_resume",
    )
    r2 = second.run("live", budget_usd=BUDGET, allow_live=True)
    assert r2.status == "completed"
    # only the request that did not complete the first time is sent again
    assert len(oa2.requests) + len(an2.requests) == 1
    reused = [
        s
        for p in r2.results
        for s in (p.source, p.target)
        if s.response.provider_metadata.get("reused_from_checkpoint")
    ]
    assert len(reused) == 3
    assert Decimal(r2.limits["spent_estimate_usd"]) > 0
    assert sent_before >= 3
    del ds


def test_live_multi_round_tools_use_fixtures_not_real_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    live_env(monkeypatch)
    tool = ToolDefinition(
        name="get_order_status",
        parameters={"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
    )
    cfg = config(request_policy=RequestPolicy(tools=[tool], max_output_tokens=100, max_tool_rounds=2))
    case = {
        "id": "t1",
        "input": "status?",
        "tool_fixtures": [{"tool": "get_order_status", "result": {"status": "shipped"}}],
        "expected_keywords": ["shipped"],
    }

    def oa_script(req: dict[str, Any]) -> Any:
        has_result = isinstance(req["input"], list) and any(
            i.get("type") == "function_call_output" for i in req["input"]
        )
        return oa_text("It shipped") if has_result else copy.deepcopy(fixture("openai/function_call.json"))

    def an_script(req: dict[str, Any]) -> Any:
        has_result = any(
            isinstance(m["content"], list) and any(b.get("type") == "tool_result" for b in m["content"])
            for m in req["messages"]
        )
        return an_text("Shipped!") if has_result else copy.deepcopy(fixture("anthropic/tool_use.json"))

    runner, oa, an = live_runner(oa_script, an_script, ds=dataset(case), cfg=cfg)
    report = runner.run("live", budget_usd=BUDGET, allow_live=True)
    assert report.results[0].classification == "both_pass"
    assert len(oa.requests) == 2 and len(an.requests) == 2
    assert an.requests[1]["messages"][-1]["content"][0]["content"] == '{"status": "shipped"}'


def test_run_inside_event_loop_is_refused() -> None:
    import asyncio

    async def inner() -> None:
        with pytest.raises(RuntimeError):
            MigrationRunner(config(), dataset(CASE), recordings=recordings([])).run("offline")

    asyncio.run(inner())
