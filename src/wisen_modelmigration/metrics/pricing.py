"""Cost estimation from explicit, versioned pricing snapshots.

The package ships **no prices**. A :class:`PricingSnapshot` records the rates you configured,
the date they took effect and where they came from. Every cost is an *estimate* from
provider-reported usage and those rates: it can differ from the invoice (service tiers, batch
discounts, tool fees, long-context surcharges, credits, rounding).

Money is computed with :class:`decimal.Decimal`. A component whose rate is missing while its
token count is non-zero makes the estimate *incomplete*; it is never priced as zero.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..exceptions import PricingError
from ..models.responses import UsageRecord
from .usage import UsageTotals, sum_usage

MILLION = Decimal(1_000_000)
QUANTUM = Decimal("0.000001")


class ModelPrice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_per_million: Decimal | None = Field(default=None, ge=0)
    output_per_million: Decimal | None = Field(default=None, ge=0)
    cached_input_per_million: Decimal | None = Field(default=None, ge=0)
    cache_write_per_million: Decimal | None = Field(default=None, ge=0)
    notes: str | None = None


class PricingSnapshot(BaseModel):
    """Rates per million tokens. Keys are ``"provider:model"`` (preferred) or ``"model"``."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default="unnamed", min_length=1, max_length=100)
    version: str = "1"
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    effective_date: date | None = None
    source: str | None = None
    verified: bool = False
    models: dict[str, ModelPrice]

    @field_validator("models")
    @classmethod
    def _non_empty(cls, value: dict[str, ModelPrice]) -> dict[str, ModelPrice]:
        if not value:
            raise ValueError("a pricing snapshot needs at least one model")
        return value

    @property
    def label(self) -> str:
        when = self.effective_date.isoformat() if self.effective_date else "undated"
        return f"{self.id}@{self.version} ({self.currency}, {when})"

    def price_for(self, provider: str, model: str) -> ModelPrice | None:
        return self.models.get(f"{provider}:{model}") or self.models.get(model)

    @classmethod
    def template(cls, labels: Iterable[str], *, snapshot_id: str = "my-pricing") -> dict[str, Any]:
        """A fill-in-the-blanks snapshot with every rate left unset."""
        return {
            "id": snapshot_id,
            "version": "1",
            "currency": "USD",
            "effective_date": None,
            "source": "where these rates were copied from (URL and date)",
            "verified": False,
            "models": {
                label: {
                    "input_per_million": None,
                    "output_per_million": None,
                    "cached_input_per_million": None,
                    "cache_write_per_million": None,
                }
                for label in labels
            },
        }


class CostEstimate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    currency: str
    amount: Decimal | None  # None when nothing could be priced
    known_amount: Decimal = Decimal(0)
    complete: bool
    components: dict[str, Decimal] = Field(default_factory=dict)
    unknown_components: list[str] = Field(default_factory=list)
    responses: int = 0
    snapshot: str | None = None


def _q(value: Decimal) -> Decimal:
    return value.quantize(QUANTUM, rounding=ROUND_HALF_EVEN)


def estimate_cost(
    usage: UsageTotals | UsageRecord | Iterable[UsageRecord | None],
    price: ModelPrice | None,
    *,
    model: str,
    currency: str = "USD",
    snapshot: str | None = None,
) -> CostEstimate:
    totals = _totals(usage)
    unknown: list[str] = []
    components: dict[str, Decimal] = {}
    if totals.responses_without_usage:
        unknown.append(f"usage not reported for {totals.responses_without_usage} response(s)")
    if price is None:
        return CostEstimate(
            model=model,
            currency=currency,
            amount=None,
            complete=False,
            unknown_components=[*unknown, "no price configured for this model"],
            responses=totals.responses,
            snapshot=snapshot,
        )
    plan = (
        ("uncached_input", totals.uncached_input_tokens, price.input_per_million, "uncached_input_tokens"),
        ("cache_read", totals.cache_read_tokens, price.cached_input_per_million, "cache_read_tokens"),
        ("cache_write", totals.cache_write_tokens, price.cache_write_per_million, "cache_write_tokens"),
        ("output", totals.output_tokens, price.output_per_million, "output_tokens"),
    )
    for name, tokens, rate, field in plan:
        missing = totals.missing.get(field, 0)
        if field in ("uncached_input_tokens", "output_tokens") and missing:
            unknown.append(f"{field} not reported for {missing} response(s)")
        if tokens == 0:
            continue
        if rate is None:
            unknown.append(f"no {name} rate configured ({tokens} tokens unpriced)")
            continue
        components[name] = _q(Decimal(tokens) * rate / MILLION)
    known = _q(sum(components.values(), Decimal(0)))
    return CostEstimate(
        model=model,
        currency=currency,
        amount=known if components or not unknown else None,
        known_amount=known,
        complete=not unknown,
        components=components,
        unknown_components=unknown,
        responses=totals.responses,
        snapshot=snapshot,
    )


def _totals(usage: UsageTotals | UsageRecord | Iterable[UsageRecord | None]) -> UsageTotals:
    if isinstance(usage, UsageTotals):
        return usage
    if isinstance(usage, UsageRecord):
        return sum_usage([usage])
    return sum_usage(usage)


class CostComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: str
    snapshot: str
    snapshot_verified: bool
    source_cost: CostEstimate
    target_cost: CostEstimate
    difference: Decimal | None  # target - source, only when both estimates are complete
    percent_difference: float | None
    source_cost_per_success: Decimal | None = None
    target_cost_per_success: Decimal | None = None
    complete: bool
    caveats: list[str] = Field(default_factory=list)


def _resolve_model(spec: Any, usage: Any, pricing: PricingSnapshot, side: str) -> tuple[str, str]:
    if spec is not None:
        if hasattr(spec, "provider") and hasattr(spec, "model"):
            return str(spec.provider), str(spec.model)
        text = str(spec)
        if ":" in text:
            provider, model = text.split(":", 1)
            return provider, model
        raise PricingError(f"{side}_model must be 'provider:model'")
    if len(pricing.models) == 1:
        key = next(iter(pricing.models))
        if ":" in key:
            provider, model = key.split(":", 1)
            return provider, model
    raise PricingError(f"pass {side}_model ('provider:model') so the right price can be selected")


def compare_costs(
    source_usage: Any,
    target_usage: Any,
    pricing: PricingSnapshot | dict[str, Any],
    *,
    source_model: Any = None,
    target_model: Any = None,
    source_successes: int | None = None,
    target_successes: int | None = None,
) -> CostComparison:
    """Estimate and compare the cost of observed usage on both sides of a migration."""
    snapshot = pricing if isinstance(pricing, PricingSnapshot) else PricingSnapshot.model_validate(pricing)
    s_provider, s_model = _resolve_model(source_model, source_usage, snapshot, "source")
    t_provider, t_model = _resolve_model(target_model, target_usage, snapshot, "target")
    source = estimate_cost(
        source_usage,
        snapshot.price_for(s_provider, s_model),
        model=f"{s_provider}:{s_model}",
        currency=snapshot.currency,
        snapshot=snapshot.label,
    )
    target = estimate_cost(
        target_usage,
        snapshot.price_for(t_provider, t_model),
        model=f"{t_provider}:{t_model}",
        currency=snapshot.currency,
        snapshot=snapshot.label,
    )
    complete = source.complete and target.complete
    difference = percent = None
    if complete and source.amount is not None and target.amount is not None:
        difference = _q(target.amount - source.amount)
        if source.amount != 0:
            percent = float((target.amount - source.amount) / source.amount * 100)
    caveats = [
        "Estimated from provider-reported usage and the configured rates; not an invoice.",
        "Evaluation traffic may differ from production traffic (prompt mix, caching, volume).",
    ]
    if not snapshot.verified:
        caveats.append("The pricing snapshot is not marked as verified.")
    if snapshot.effective_date is None:
        caveats.append("The pricing snapshot has no effective date.")

    def per_success(est: CostEstimate, n: int | None) -> Decimal | None:
        if n is None or n <= 0 or not est.complete or est.amount is None:
            return None
        return _q(est.amount / Decimal(n))

    return CostComparison(
        currency=snapshot.currency,
        snapshot=snapshot.label,
        snapshot_verified=snapshot.verified,
        source_cost=source,
        target_cost=target,
        difference=difference,
        percent_difference=percent,
        source_cost_per_success=per_success(source, source_successes),
        target_cost_per_success=per_success(target, target_successes),
        complete=complete,
        caveats=caveats,
    )
