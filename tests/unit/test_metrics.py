"""Usage normalization, pricing, latency and statistics."""

from __future__ import annotations

from decimal import Decimal

import pytest
from helpers import fixture, pricing

from wisen_modelmigration import (
    PricingSnapshot,
    UsageRecord,
    compare_costs,
    compare_latency,
    estimate_cost,
    latency_stats,
    mcnemar,
    normalize_anthropic_usage,
    normalize_openai_usage,
    percentile,
    sum_usage,
    wilson_interval,
)
from wisen_modelmigration.exceptions import PricingError, UsageError
from wisen_modelmigration.metrics.pricing import ModelPrice
from wisen_modelmigration.metrics.statistics import variance

# ------------------------------------------------------------------------------- usage


def test_openai_cached_and_cache_write_are_subsets_of_input() -> None:
    u = normalize_openai_usage(
        {
            "input_tokens": 12000,
            "input_tokens_details": {"cached_tokens": 4000, "cache_write_tokens": 7000},
            "output_tokens": 500,
            "output_tokens_details": {"reasoning_tokens": 300},
            "total_tokens": 12500,
        }
    )
    assert u is not None
    assert u.input_tokens == 12000
    assert u.uncached_input_tokens == 1000  # 12000 - 4000 - 7000, as in the provider documentation
    assert u.cache_read_tokens == 4000 and u.cache_write_tokens == 7000
    assert u.reasoning_tokens == 300 and u.output_tokens == 500
    assert u.total_tokens == 12500


def test_anthropic_cache_tokens_are_additive() -> None:
    u = normalize_anthropic_usage(fixture("anthropic/structured.json")["usage"])
    assert u is not None
    assert u.uncached_input_tokens == 50
    assert u.cache_write_tokens == 300 and u.cache_read_tokens == 1000
    assert u.input_tokens == 1350
    assert u.total_tokens == 1380


def test_anthropic_thinking_tokens_extracted() -> None:
    u = normalize_anthropic_usage(fixture("anthropic/thinking_then_text.json")["usage"])
    assert u is not None and u.reasoning_tokens == 110 and u.output_tokens == 150


def test_missing_fields_stay_none_not_zero() -> None:
    u = normalize_openai_usage({"input_tokens": 10, "output_tokens": 2})
    assert u is not None
    assert u.cache_read_tokens is None and u.reasoning_tokens is None
    assert any("cached_tokens not reported" in n for n in u.notes)
    a = normalize_anthropic_usage({"input_tokens": 10, "output_tokens": 2})
    assert a is not None and a.cache_read_tokens is None
    assert normalize_openai_usage(None) is None


@pytest.mark.parametrize(
    "raw",
    [
        {"input_tokens": -1, "output_tokens": 2},
        {"input_tokens": 10, "output_tokens": "2"},
        {"input_tokens": 10.5, "output_tokens": 2},
        {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 20}, "output_tokens": 1},
    ],
)
def test_impossible_usage_rejected(raw: dict) -> None:
    with pytest.raises(UsageError):
        normalize_openai_usage(raw)


def test_reasoning_cannot_exceed_output() -> None:
    with pytest.raises(UsageError):
        UsageRecord(provider="x", output_tokens=5, reasoning_tokens=6)


def test_sum_usage_tracks_missing_responses() -> None:
    totals = sum_usage([UsageRecord(provider="x", input_tokens=10, uncached_input_tokens=10, output_tokens=5), None])
    assert totals.responses == 2 and totals.responses_without_usage == 1
    assert totals.input_tokens == 10 and not totals.complete


# ------------------------------------------------------------------------------ pricing


def test_estimate_cost_uses_decimal_per_component() -> None:
    price = ModelPrice(
        input_per_million=Decimal("2"), cached_input_per_million=Decimal("0.2"), output_per_million=Decimal("8")
    )
    usage = normalize_openai_usage(fixture("openai/structured.json")["usage"])
    est = estimate_cost(usage, price, model="openai:m")
    # 144 uncached * 2 + 256 cached * 0.2 + 40 output * 8, per million
    assert est.amount == Decimal("0.000659")
    assert est.complete and isinstance(est.amount, Decimal)


def test_missing_rate_makes_estimate_incomplete_not_zero() -> None:
    price = ModelPrice(input_per_million=Decimal("2"), output_per_million=Decimal("8"))
    usage = UsageRecord(
        provider="openai", input_tokens=100, uncached_input_tokens=50, cache_read_tokens=50, output_tokens=10
    )
    est = estimate_cost(usage, price, model="openai:m")
    assert not est.complete
    assert any("cache_read" in u for u in est.unknown_components)
    assert est.known_amount == Decimal("0.00018")


def test_no_price_configured() -> None:
    est = estimate_cost(
        UsageRecord(provider="x", input_tokens=1, uncached_input_tokens=1, output_tokens=1), None, model="x:y"
    )
    assert est.amount is None and not est.complete


def test_compare_costs_difference_and_percent() -> None:
    src = [UsageRecord(provider="openai", input_tokens=1000, uncached_input_tokens=1000, output_tokens=100)]
    tgt = [UsageRecord(provider="anthropic", input_tokens=1000, uncached_input_tokens=1000, output_tokens=100)]
    result = compare_costs(
        src,
        tgt,
        pricing(),
        source_model="openai:src-model",
        target_model="anthropic:tgt-model",
        source_successes=1,
        target_successes=1,
    )
    assert result.source_cost.amount == Decimal("0.002800")
    assert result.target_cost.amount == Decimal("0.004500")
    assert result.difference == Decimal("0.001700")
    assert result.percent_difference == pytest.approx(60.714, rel=1e-3)
    assert result.complete and result.target_cost_per_success == Decimal("0.004500")
    assert any("not an invoice" in c for c in result.caveats)


def test_compare_costs_requires_model_when_ambiguous() -> None:
    with pytest.raises(PricingError):
        compare_costs([], [], pricing())


def test_pricing_snapshot_validation() -> None:
    with pytest.raises(ValueError):
        PricingSnapshot.model_validate({"id": "x", "models": {}})
    with pytest.raises(ValueError):
        PricingSnapshot.model_validate({"id": "x", "models": {"a": {"input_per_million": "-1"}}})
    with pytest.raises(ValueError):
        PricingSnapshot.model_validate({"id": "x", "currency": "usd", "models": {"a": {}}})
    template = PricingSnapshot.template(["openai:a", "anthropic:b"])
    assert template["models"]["openai:a"]["input_per_million"] is None


def test_unverified_snapshot_is_flagged() -> None:
    snap = pricing().model_copy(update={"verified": False, "effective_date": None})
    result = compare_costs([], [], snap, source_model="openai:src-model", target_model="anthropic:tgt-model")
    assert any("not marked as verified" in c for c in result.caveats)
    assert any("no effective date" in c for c in result.caveats)


# -------------------------------------------------------------------- latency and statistics


def test_percentile_linear_interpolation() -> None:
    data = [1, 2, 3, 4]
    assert percentile(data, 50) == 2.5
    assert percentile(data, 0) == 1 and percentile(data, 100) == 4
    assert percentile(data, 90) == pytest.approx(3.7)
    assert percentile([], 50) is None
    assert percentile([5], 95) == 5
    with pytest.raises(ValueError):
        percentile(data, 101)


def test_latency_stats_and_comparison() -> None:
    stats = latency_stats([100, 200, 300, 400, 500])
    assert stats.median_ms == 300 and stats.min_ms == 100 and stats.max_ms == 500 and stats.count == 5
    weak = compare_latency([(100, 150)] * 5, min_samples=20)
    assert not weak.conclusive and "indicative" in (weak.note or "")
    strong = compare_latency([(100, 150)] * 25, min_samples=20)
    assert strong.conclusive and strong.median_change_percent == pytest.approx(50)
    assert strong.median_paired_difference_ms == 50


def test_wilson_interval_bounds() -> None:
    iv = wilson_interval(9, 10)
    assert iv is not None and 0.59 < iv.low < 0.6 and 0.98 < iv.high <= 1
    assert wilson_interval(0, 0) is None
    edge = wilson_interval(0, 5)
    assert edge is not None and edge.low == 0
    with pytest.raises(ValueError):
        wilson_interval(6, 5)


def test_mcnemar_exact() -> None:
    weak = mcnemar(3, 0, 5, min_pairs=10)
    assert not weak.conclusive and weak.p_value is None and not weak.significant
    result = mcnemar(10, 0, 40)
    assert result.conclusive and result.p_value == pytest.approx(2 / 1024) and result.significant
    tie = mcnemar(0, 0, 30)
    assert tie.p_value == 1.0 and not tie.significant


def test_variance() -> None:
    assert variance([1]) is None
    assert variance([1, 1, 1]) == 0
    assert variance([0, 1]) == pytest.approx(0.5)
