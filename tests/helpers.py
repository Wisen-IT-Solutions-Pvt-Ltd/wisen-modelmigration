"""Test helpers: fixture loading, config builders and scriptable fake provider transports."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from wisen_modelmigration import (
    MigrationConfig,
    MigrationDataset,
    ModelTarget,
    PricingSnapshot,
    RecordingSet,
    RequestPolicy,
    TestCase,
)
from wisen_modelmigration.exceptions import ProviderError
from wisen_modelmigration.providers.anthropic import AnthropicMessagesAdapter
from wisen_modelmigration.providers.base import RawResult
from wisen_modelmigration.providers.openai import OpenAIResponsesAdapter

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
EXAMPLES = ROOT / "examples"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def pricing() -> PricingSnapshot:
    return PricingSnapshot.model_validate(
        {
            "id": "test-rates",
            "version": "1",
            "currency": "USD",
            "effective_date": "2026-01-01",
            "verified": True,
            "models": {
                "openai:src-model": {
                    "input_per_million": "2",
                    "cached_input_per_million": "0.2",
                    "output_per_million": "8",
                },
                "anthropic:tgt-model": {
                    "input_per_million": "3",
                    "cached_input_per_million": "0.3",
                    "cache_write_per_million": "3.75",
                    "output_per_million": "15",
                },
            },
        }
    )


def config(**overrides: Any) -> MigrationConfig:
    data: dict[str, Any] = {
        "name": "test-migration",
        "source": ModelTarget(provider="openai", model="src-model"),
        "target": ModelTarget(provider="anthropic", model="tgt-model"),
        "request_policy": RequestPolicy(instructions="Be brief.", max_output_tokens=200),
        "pricing_snapshot": pricing(),
    }
    data.update(overrides)
    return MigrationConfig(**data)


def dataset(*cases: TestCase | dict[str, Any], name: str = "ds") -> MigrationDataset:
    return MigrationDataset(
        name=name, cases=[c if isinstance(c, TestCase) else TestCase.model_validate(c) for c in cases]
    )


def oa_text(text: str, rid: str = "resp_t", inp: int = 100, out: int = 10) -> dict[str, Any]:
    body = copy.deepcopy(fixture("openai/text_completed.json"))
    body["id"] = rid
    body["output"][0]["content"][0]["text"] = text
    body["usage"].update({"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out})
    return body


def an_text(text: str, mid: str = "msg_t", inp: int = 100, out: int = 10) -> dict[str, Any]:
    body = copy.deepcopy(fixture("anthropic/text_end_turn.json"))
    body["id"] = mid
    body["content"][0]["text"] = text
    body["usage"].update({"input_tokens": inp, "output_tokens": out})
    return body


def recordings(entries: list[dict[str, Any]]) -> RecordingSet:
    return RecordingSet.model_validate({"entries": entries})


def rec(
    case_id: str,
    side: str,
    body: dict[str, Any] | None = None,
    *,
    rounds: list[dict[str, Any]] | None = None,
    latency: float | None = 100.0,
    rep: int = 0,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    provider = "openai" if side == "source" else "anthropic"
    entry: dict[str, Any] = {
        "case_id": case_id,
        "side": side,
        "repetition": rep,
        "provider": provider,
        "latency_ms": latency,
    }
    if error is not None:
        entry["error"] = error
    else:
        entry["rounds"] = rounds if rounds is not None else [body]
    return entry


Script = Callable[[dict[str, Any]], dict[str, Any] | BaseException]


class _Scripted:
    """Mixin: answers requests from a script instead of the network."""

    def __init__(self, script: Script) -> None:
        super().__init__()
        self.script = script
        self.requests: list[dict[str, Any]] = []

    async def agenerate(self, target: ModelTarget, request: dict[str, Any]) -> RawResult:  # type: ignore[override]
        self.requests.append(copy.deepcopy(request))
        outcome = self.script(request)
        if isinstance(outcome, BaseException):
            raise outcome
        return RawResult(body=outcome, request_id=f"req_{len(self.requests)}")

    def generate(self, target: ModelTarget, request: dict[str, Any]) -> RawResult:  # type: ignore[override]
        import asyncio

        return asyncio.run(self.agenerate(target, request))


class FakeOpenAI(_Scripted, OpenAIResponsesAdapter):
    pass


class FakeAnthropic(_Scripted, AnthropicMessagesAdapter):
    pass


def always(body: dict[str, Any]) -> Script:
    return lambda _request: copy.deepcopy(body)


def error(kind: str, status: int | None = None, retry_after: float | None = None) -> ProviderError:
    from wisen_modelmigration.exceptions import RETRYABLE_KINDS

    return ProviderError(
        f"fake {kind}", kind=kind, status_code=status, retryable=kind in RETRYABLE_KINDS, retry_after=retry_after
    )


def live_env(monkeypatch: Any) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-real-key-000000000000")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key-000000000")


BUDGET = Decimal("5")
