"""Spending, request and retry limits for live evaluation.

Before each provider request the guard *reserves* a worst-case cost:

    input bound  = UTF-8 bytes of the serialized request (+ a fixed framing allowance)
    output bound = the request's output-token limit
    reservation  = input bound x max(input rate, cache-write rate) + output bound x output rate

The input bound relies on byte-level tokenizers producing at most about one token per byte;
it is a deliberately pessimistic heuristic, not a guarantee. After the response arrives the
reservation is replaced by the cost of the provider-reported usage. A request is refused when
its reservation does not fit in the remaining budget.

Timeouts and connection errors keep their reservation (the provider may have processed and
billed the request). Other errors release it. None of this is a financial guarantee: provider
billing can include charges this package cannot see.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..exceptions import BudgetExceededError, ConfigurationError
from ..metrics.pricing import MILLION, ModelPrice, PricingSnapshot, estimate_cost
from ..models.configuration import ModelTarget
from ..models.responses import UsageRecord

FRAMING_TOKENS = 256


def output_limit(request: dict[str, Any], provider: str) -> int | None:
    value = request.get("max_tokens" if provider == "anthropic" else "max_output_tokens")
    return value if isinstance(value, int) else None


def input_token_bound(request: dict[str, Any]) -> int:
    body = {k: v for k, v in request.items() if k != "model"}
    return len(json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")) + FRAMING_TOKENS


def worst_case_cost(request: dict[str, Any], provider: str, price: ModelPrice) -> Decimal:
    limit = output_limit(request, provider)
    if limit is None:
        raise ConfigurationError("live evaluation needs an output-token limit to bound cost")
    if price.input_per_million is None or price.output_per_million is None:
        raise ConfigurationError("live evaluation needs input and output rates in the pricing snapshot")
    input_rate = max(r for r in (price.input_per_million, price.cache_write_per_million) if r is not None)
    return (Decimal(input_token_bound(request)) * input_rate + Decimal(limit) * price.output_per_million) / MILLION


@dataclass
class SpendState:
    committed: Decimal = Decimal(0)
    reserved: Decimal = Decimal(0)
    requests: int = 0
    retries: int = 0
    tokens: int = 0
    stopped: str | None = None
    unpriced_usage: list[str] = field(default_factory=list)


class SpendGuard:
    def __init__(
        self,
        *,
        budget_usd: Decimal | None,
        max_requests: int | None,
        max_total_tokens: int | None,
        retry_budget: int,
        pricing: PricingSnapshot | None,
        initial: SpendState | None = None,
    ) -> None:
        self.budget = budget_usd
        self.max_requests = max_requests
        self.max_total_tokens = max_total_tokens
        self.retry_budget = retry_budget
        self.pricing = pricing
        self.state = initial or SpendState()
        self._lock = asyncio.Lock()

    def price(self, target: ModelTarget) -> ModelPrice | None:
        return self.pricing.price_for(target.provider, target.model) if self.pricing else None

    def require_pricing(self, targets: list[ModelTarget]) -> None:
        for target in targets:
            price = self.price(target)
            if price is None or price.input_per_million is None or price.output_per_million is None:
                raise ConfigurationError(
                    f"no input/output rates for {target.label} in the pricing snapshot; live evaluation with a "
                    "budget needs them to bound spending"
                )

    async def reserve(self, target: ModelTarget, request: dict[str, Any], *, is_retry: bool) -> Decimal:
        async with self._lock:
            if self.state.stopped:
                raise BudgetExceededError(self.state.stopped)
            if self.max_requests is not None and self.state.requests >= self.max_requests:
                self.state.stopped = f"request limit reached ({self.max_requests})"
                raise BudgetExceededError(self.state.stopped)
            if is_retry and self.state.retries >= self.retry_budget:
                raise BudgetExceededError(f"retry budget exhausted ({self.retry_budget})")
            if self.max_total_tokens is not None and self.state.tokens >= self.max_total_tokens:
                self.state.stopped = f"token limit reached ({self.max_total_tokens})"
                raise BudgetExceededError(self.state.stopped)
            amount = Decimal(0)
            if self.budget is not None:
                price = self.price(target)
                if price is None:
                    raise ConfigurationError(f"no price for {target.label}")
                amount = worst_case_cost(request, target.provider, price)
                if self.state.committed + self.state.reserved + amount > self.budget:
                    self.state.stopped = (
                        f"budget would be exceeded: spent {self.state.committed:.6f}, reserved "
                        f"{self.state.reserved:.6f}, next request may cost up to {amount:.6f} of {self.budget}"
                    )
                    raise BudgetExceededError(self.state.stopped)
            self.state.reserved += amount
            self.state.requests += 1
            if is_retry:
                self.state.retries += 1
            return amount

    async def settle(self, target: ModelTarget, reservation: Decimal, usage: UsageRecord | None) -> Decimal:
        """Replace a reservation with the cost of reported usage. Returns the committed amount."""
        async with self._lock:
            self.state.reserved -= reservation
            cost = reservation  # keep the pessimistic amount if usage cannot be priced
            price = self.price(target)
            if usage is not None and price is not None:
                estimate = estimate_cost(usage, price, model=target.label)
                if estimate.complete and estimate.amount is not None:
                    cost = estimate.amount
                else:
                    self.state.unpriced_usage.append(target.label)
            if usage is not None and usage.total_tokens is not None:
                self.state.tokens += usage.total_tokens
            self.state.committed += cost
            return cost

    async def release(self, reservation: Decimal, *, keep: bool) -> None:
        async with self._lock:
            self.state.reserved -= reservation
            if keep:
                self.state.committed += reservation

    def snapshot(self) -> dict[str, Any]:
        return {
            "budget_usd": str(self.budget) if self.budget is not None else None,
            "spent_estimate_usd": str(self.state.committed),
            "requests_sent": self.state.requests,
            "max_requests": self.max_requests,
            "retries": self.state.retries,
            "retry_budget": self.retry_budget,
            "tokens": self.state.tokens,
            "max_total_tokens": self.max_total_tokens,
            "stopped": self.state.stopped,
        }
