"""Optional LLM-as-judge: explicit permission, budget, structured output, disclosures, calibration."""

from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

import pytest
from helpers import FakeAnthropic, an_text, config, dataset, fixture, oa_text, rec, recordings

from wisen_modelmigration import JudgeConfig, MigrationRunner, ModelTarget, calibrate_judge, run_judges
from wisen_modelmigration.evaluation.judges import JudgeResult
from wisen_modelmigration.exceptions import ConfigurationError, LiveModeNotAuthorizedError

CASES = [
    {"id": "c1", "input": "Summarize", "expected_keywords": ["refund"]},
    {"id": "c2", "input": "Summarize", "expected_keywords": ["late"]},
]


def report(capture: str = "full") -> Any:
    entries = [
        rec(c["id"], s, oa_text("refund late") if s == "source" else an_text("refund late"))
        for c in CASES
        for s in ("source", "target")
    ]
    return MigrationRunner(config(), dataset(*CASES), recordings=recordings(entries), content_capture=capture).run(
        "offline"
    )  # type: ignore[arg-type]


def judge_reply(score: int, verdict: str = "pass") -> dict[str, Any]:
    body = copy.deepcopy(fixture("anthropic/text_end_turn.json"))
    body["content"][0]["text"] = json.dumps({"score": score, "verdict": verdict, "rationale": "ok"})
    return body


JUDGE = JudgeConfig(
    id="j1", target=ModelTarget(provider="anthropic", model="tgt-model"), rubric="Is it a faithful summary?"
)


def test_judges_need_explicit_permission_and_full_content() -> None:
    with pytest.raises(LiveModeNotAuthorizedError):
        asyncio.run(run_judges(report(), dataset(*CASES), [JUDGE], budget_usd="1", pricing=config().pricing_snapshot))
    with pytest.raises(ConfigurationError):
        asyncio.run(
            run_judges(
                report("redacted"),
                dataset(*CASES),
                [JUDGE],
                allow_content_transmission=True,
                budget_usd="1",
                pricing=config().pricing_snapshot,
            )
        )
    with pytest.raises(ConfigurationError):
        asyncio.run(
            run_judges(
                report(),
                dataset(*CASES),
                [],
                allow_content_transmission=True,
                budget_usd="1",
                pricing=config().pricing_snapshot,
            )
        )


def test_judge_scores_are_subjective_and_disclosed() -> None:
    scores = iter([5, 2, 4, 1])
    fake = FakeAnthropic(lambda _r: judge_reply(next(scores)))
    jr = asyncio.run(
        run_judges(
            report(),
            dataset(*CASES),
            [JUDGE],
            allow_content_transmission=True,
            budget_usd="1",
            pricing=config().pricing_snapshot,
            adapters={"anthropic": fake},
        )
    )
    assert len(jr.results) == 4 and all(r.subjective and r.status == "scored" for r in jr.results)
    sent = fake.requests[0]
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert "<response_to_grade>" in sent["messages"][0]["content"][0]["text"]
    target = next(s for s in jr.summaries if s.side == "target")
    assert target.scored == 2 and target.pass_rate is not None
    assert any("shares a provider" in d for d in jr.disclosures) and any("single judge" in d for d in jr.disclosures)
    assert jr.spend["requests_sent"] == 4


def test_invalid_judge_output_is_an_error() -> None:
    fake = FakeAnthropic(lambda _r: an_text("not json"))
    jr = asyncio.run(
        run_judges(
            report(),
            dataset(*CASES),
            [JUDGE],
            allow_content_transmission=True,
            budget_usd="1",
            pricing=config().pricing_snapshot,
            adapters={"anthropic": fake},
            sides=("target",),
        )
    )
    assert {r.status for r in jr.results} == {"error"}


def test_judge_budget_is_enforced() -> None:
    fake = FakeAnthropic(lambda _r: judge_reply(5))
    jr = asyncio.run(
        run_judges(
            report(),
            dataset(*CASES),
            [JUDGE],
            allow_content_transmission=True,
            budget_usd="0.000001",
            pricing=config().pricing_snapshot,
            adapters={"anthropic": fake},
        )
    )
    assert fake.requests == [] and {r.status for r in jr.results} == {"skipped"}


def test_calibration() -> None:
    results = [
        JudgeResult(
            case_id=f"c{i}",
            side="target",
            repetition=0,
            judge_id="j",
            judge_model="m",
            prompt_version="1",
            status="scored",
            score=5,
            passed=i % 2 == 0,
        )
        for i in range(10)
    ]
    labels = {(f"c{i}", "target", 0): i % 2 == 0 for i in range(10)}
    cal = calibrate_judge(results, labels, "j")
    assert cal.agreement == 1.0 and cal.cohen_kappa == pytest.approx(1.0) and "imprecise" in cal.note
    assert calibrate_judge(results, {}, "j").agreement is None
