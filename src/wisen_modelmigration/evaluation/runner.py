"""Paired migration evaluation.

``MigrationRunner`` sends the same test case to the source and the target configuration (live
mode) or replays recorded responses for both (offline mode), evaluates every response with the
same deterministic assertions, and pairs the results by case ID and repetition.

Live mode is refused unless all of the following hold:

* ``allow_live=True`` is passed explicitly (the CLI flag is ``--authorize-live``);
* a spending ceiling (``budget_usd``) is set and the pricing snapshot has input and output
  rates for both models, so every request can be bounded before it is sent;
* every request has an output-token limit;
* provider SDKs are installed and credentials are present in the environment.

Real tools are never executed: tool calls are answered only from the case's deterministic
fixtures. The SDKs' own retries are disabled; the runner retries transient errors itself, within
``ModelTarget.max_retries`` per request and ``ExecutionLimits.retry_budget`` per run.
"""

from __future__ import annotations

import asyncio
import os
import platform
import random
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from importlib import metadata
from pathlib import Path
from typing import Any, Literal

from .._util import fingerprint, utcnow
from .._version import __version__
from ..compatibility.analyzer import CompatibilityReport, check_compatibility
from ..datasets.validator import validate_dataset
from ..exceptions import (
    BudgetExceededError,
    ConfigurationError,
    DatasetError,
    LiveModeNotAuthorizedError,
    MissingCredentialsError,
    ProviderError,
)
from ..metrics.pricing import PricingSnapshot
from ..models.configuration import MigrationConfig, ModelTarget
from ..models.datasets import MigrationDataset, TestCase
from ..models.responses import NormalizedResponse, ProviderErrorInfo, Side, ToolCallRecord, UsageRecord
from ..models.results import EvaluationReport, PairedCaseResult, Provenance, SideCaseResult
from ..privacy import CAPTURE_LEVELS, CaptureLevel, apply_capture, scrub_observed
from ..providers.base import BaseAdapter, error_info, get_adapter
from ..providers.recorded import RecordingEntry, RecordingSet, RecordingWriter
from .aggregate import classify_pair, compare_pairs, summarize_side
from .assertions import evaluator_versions
from .budget import SpendGuard
from .checkpoint import Checkpoint, MemoryCheckpoint, request_key
from .engine import evaluate_response

Mode = Literal["offline", "live"]
FATAL_KINDS = frozenset({"authentication", "permission", "sdk_missing", "not_found"})
KEEP_RESERVATION_KINDS = frozenset({"timeout", "connection"})
MAX_BACKOFF_SECONDS = 60.0


def sdk_versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for name in ("openai", "anthropic"):
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = None
    return out


def check_credentials(provider: str) -> None:
    if provider == "openai":
        if not os.environ.get("OPENAI_API_KEY"):
            raise MissingCredentialsError("OPENAI_API_KEY is not set")
    elif provider == "anthropic":
        env = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID")
        profile_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "anthropic"
        if not any(os.environ.get(k) for k in env) and not profile_dir.is_dir():
            raise MissingCredentialsError(
                "no Anthropic credentials found (ANTHROPIC_API_KEY, or a profile from 'ant auth login')"
            )


class _RateLimiter:
    def __init__(self, per_minute: int | None) -> None:
        self.interval = 60.0 / per_minute if per_minute else 0.0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        if not self.interval:
            return
        async with self._lock:
            now = time.monotonic()
            delay = self._next - now
            self._next = max(now, self._next) + self.interval
        if delay > 0:
            await asyncio.sleep(delay)


def _combine_usage(records: list[UsageRecord | None]) -> UsageRecord | None:
    present = [r for r in records if r is not None]
    if not present:
        return None
    if len(present) == 1 and len(records) == 1:
        return present[0]
    fields = (
        "input_tokens",
        "uncached_input_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "output_tokens",
        "reasoning_tokens",
        "total_tokens",
    )
    values: dict[str, Any] = {}
    notes = [f"summed over {len(records)} tool rounds"]
    for name in fields:
        parts = [getattr(r, name) if r is not None else None for r in records]
        values[name] = None if any(p is None for p in parts) else sum(p for p in parts if p is not None)
    for r in present:
        notes += r.notes
    return UsageRecord(provider=present[0].provider, notes=sorted(set(notes)), **values)


class MigrationRunner:
    def __init__(
        self,
        config: MigrationConfig,
        dataset: MigrationDataset,
        *,
        recordings: RecordingSet | str | Path | None = None,
        adapters: dict[str, BaseAdapter] | None = None,
        checkpoint: Checkpoint | None = None,
        content_capture: CaptureLevel = "redacted",
        run_id: str | None = None,
        progress: Callable[[int, int], None] | None = None,
        min_pairs_for_significance: int = 10,
        min_latency_samples: int = 20,
    ) -> None:
        if content_capture not in CAPTURE_LEVELS:
            raise ConfigurationError(f"content_capture must be one of {CAPTURE_LEVELS}")
        self.config = config
        self.dataset = dataset
        if isinstance(recordings, str | Path):
            recordings = RecordingSet.load(recordings)
        self.recordings = recordings
        self.adapters = adapters or {}
        self.checkpoint = checkpoint or MemoryCheckpoint()
        self.content_capture = content_capture
        self.run_id = run_id or "run_" + uuid.uuid4().hex[:20]
        self.progress = progress
        self.min_pairs = min_pairs_for_significance
        self.min_latency_samples = min_latency_samples
        self.recorder = RecordingWriter()
        self._requests: dict[tuple[Side, str], dict[str, Any]] = {}
        self._warnings: list[str] = []
        self._fatal: str | None = None
        self._failures: dict[Side, int] = {"source": 0, "target": 0}
        self._open_circuit: dict[Side, bool] = {"source": False, "target": False}
        self._is_cancelled: Callable[[], bool] = lambda: False
        self._guard: SpendGuard | None = None
        self._rng = random.Random(config.execution_limits.seed)
        self._limiters: dict[str, _RateLimiter] = {}
        self._provider_sem: dict[str, asyncio.Semaphore] = {}
        self._stop_reason: str | None = None
        self._executed = 0
        self._recording_index: dict[tuple[str, str, int], RecordingEntry] | None = None

    # ------------------------------------------------------------------------------ helpers
    def adapter(self, provider: str) -> BaseAdapter:
        if provider not in self.adapters:
            self.adapters[provider] = get_adapter(provider)
        return self.adapters[provider]

    def _target(self, side: Side) -> ModelTarget:
        return self.config.source if side == "source" else self.config.target

    def _instructions(self, side: Side) -> str | None:
        return self.config.request_policy.instructions if side == "source" else self.config.target_instructions()

    def _expects_json(self, case: TestCase) -> bool:
        return case.expected_schema is not None or self.config.request_policy.output_schema is not None

    def _skipped(self, case: TestCase, side: Side, repetition: int, reason: str) -> NormalizedResponse:
        target = self._target(side)
        return NormalizedResponse(
            provider=target.provider,
            model=target.model,
            case_id=case.id,
            side=side,
            repetition=repetition,
            outcome="skipped",
            skip_reason=reason,
            attempts=0,
        )

    def _preflight(self) -> None:
        problems = validate_dataset(self.dataset, self.config.request_policy)
        errors = [p for p in problems if p.severity == "error"]
        if errors:
            raise DatasetError("; ".join(f"{p.case_id or 'dataset'}: {p.message}" for p in errors[:10]))
        policy = self.config.request_policy
        for side in ("source", "target"):
            target = self._target(side)
            adapter = self.adapter(target.provider)
            for case in self.dataset.cases:
                text_size = (
                    sum(len(t.content or "") for t in case.input) if isinstance(case.input, list) else len(case.input)
                )
                if text_size + len(case.context or "") > self.config.execution_limits.max_input_chars_per_case:
                    raise DatasetError(f"{case.id}: input exceeds max_input_chars_per_case")
                request = adapter.build_request(target, policy, case, instructions=self._instructions(side))
                bad = adapter.validate_request(request)
                if bad:
                    raise ConfigurationError(f"{side} request for {case.id}: {'; '.join(bad)}")
                self._requests[(side, case.id)] = request

    def _jobs(self, repetitions: int) -> list[tuple[TestCase, int, tuple[Side, Side]]]:
        order = self.config.execution_limits.order
        jobs: list[tuple[TestCase, int, tuple[Side, Side]]] = []
        index = 0
        for rep in range(repetitions):
            for case in self.dataset.cases:
                if order == "source_first":
                    sides: tuple[Side, Side] = ("source", "target")
                elif order == "target_first":
                    sides = ("target", "source")
                elif order == "alternating":
                    sides = ("source", "target") if index % 2 == 0 else ("target", "source")
                else:
                    sides = ("source", "target") if self._rng.random() < 0.5 else ("target", "source")
                jobs.append((case, rep, sides))
                index += 1
        if order == "randomized":
            self._rng.shuffle(jobs)
        return jobs

    # ------------------------------------------------------------------------- tool fixtures
    def _apply_fixtures(
        self, case: TestCase, calls: list[ToolCallRecord], round_index: int
    ) -> tuple[list[ToolCallRecord], list[tuple[ToolCallRecord, Any, bool]] | None]:
        annotated = []
        results: list[tuple[ToolCallRecord, Any, bool]] = []
        all_matched = bool(calls)
        for call in calls:
            fixture = next((f for f in case.tool_fixtures if f.matches(call.tool_name, call.arguments)), None)
            updated = call.model_copy(
                update={
                    "round_index": round_index,
                    "fixture_matched": fixture is not None if case.tool_fixtures else None,
                    "fixture_result": fixture.result if fixture else None,
                }
            )
            annotated.append(updated)
            if fixture is None:
                all_matched = False
            else:
                results.append((updated, fixture.result, fixture.is_error))
        return annotated, (results if all_matched else None)

    def _combine(
        self, rounds: list[NormalizedResponse], *, latency: float | None, attempts: int, request_id: str | None
    ) -> NormalizedResponse:
        final = rounds[-1]
        calls: list[ToolCallRecord] = []
        for r in rounds:
            calls += r.tool_calls
        calls = [c.model_copy(update={"sequence_index": i}) for i, c in enumerate(calls)]
        return final.model_copy(
            update={
                "tool_calls": calls,
                "tool_rounds": len(rounds) - 1,
                "usage": _combine_usage([r.usage for r in rounds]),
                "latency_ms": latency,
                "attempts": attempts,
                "request_id": request_id or final.request_id,
            }
        )

    # --------------------------------------------------------------------------- offline path
    def _replay(self, case: TestCase, side: Side, repetition: int) -> NormalizedResponse:
        target = self._target(side)
        if self._recording_index is None and self.recordings is not None:
            self._recording_index = self.recordings.index()
        entry = (self._recording_index or {}).get((case.id, side, repetition))
        if entry is None:
            return self._skipped(case, side, repetition, "no recorded response")
        if entry.provider != target.provider:
            return self._skipped(case, side, repetition, f"recording is for {entry.provider}, not {target.provider}")
        if entry.error is not None:
            return NormalizedResponse(
                provider=target.provider,
                model=entry.model or target.model,
                case_id=case.id,
                side=side,
                repetition=repetition,
                outcome="provider_error",
                error=ProviderErrorInfo(
                    kind=entry.error.kind,
                    message=entry.error.message,
                    status_code=entry.error.status_code,
                    retryable=entry.error.retryable,
                ),
                latency_ms=entry.latency_ms,
                attempts=entry.attempts,
                request_id=entry.request_id,
            )
        adapter = self.adapter(target.provider)
        rounds: list[NormalizedResponse] = []
        policy = self.config.request_policy
        for index, raw in enumerate(entry.rounds):
            normalized = adapter.normalize_response(
                raw, case_id=case.id, side=side, repetition=repetition, expects_json=self._expects_json(case)
            )
            calls, results = self._apply_fixtures(case, normalized.tool_calls, index)
            normalized = normalized.model_copy(update={"tool_calls": calls})
            rounds.append(normalized)
            more = index + 1 < len(entry.rounds)
            if not (results is not None and calls and index < policy.max_tool_rounds and more):
                if more:
                    self._warnings.append(f"{case.id}/{side}: recording has unused tool rounds")
                break
        return self._combine(rounds, latency=entry.latency_ms, attempts=entry.attempts, request_id=entry.request_id)

    # ------------------------------------------------------------------------------ live path
    async def _send(
        self, side: Side, target: ModelTarget, adapter: BaseAdapter, request: dict[str, Any]
    ) -> tuple[dict[str, Any], str | None, float, int, Decimal]:
        assert self._guard is not None
        attempt = 0
        limiter = self._limiters[target.provider]
        while True:
            reservation = await self._guard.reserve(target, request, is_retry=attempt > 0)
            await limiter.wait()
            started = time.perf_counter()
            try:
                async with self._provider_sem[target.provider]:
                    raw = await adapter.agenerate(target, request)
            except ProviderError as exc:
                await self._guard.release(reservation, keep=exc.kind in KEEP_RESERVATION_KINDS)
                if exc.retryable and attempt < target.max_retries and not self._is_cancelled():
                    delay = exc.retry_after if exc.retry_after is not None else min(30.0, 0.5 * 2**attempt)
                    delay = min(MAX_BACKOFF_SECONDS, delay) * (0.5 + self._rng.random() / 2)
                    await asyncio.sleep(delay)
                    attempt += 1
                    continue
                exc.attempts = attempt + 1  # type: ignore[attr-defined]
                raise
            latency = (time.perf_counter() - started) * 1000
            return raw.body, raw.request_id, latency, attempt + 1, reservation

    async def _live(self, case: TestCase, side: Side, repetition: int) -> NormalizedResponse:
        target = self._target(side)
        key = request_key(case.id, side, repetition)
        cached = self.checkpoint.get(f"{self.run_id}|{key}")
        if cached is not None:
            response, recording = cached
            cost = response.provider_metadata.get("estimated_cost")
            if cost and self._guard is not None:
                self._guard.state.committed += Decimal(str(cost))
            if recording:
                self.recorder.add(RecordingEntry.model_validate(recording))
            return response.model_copy(
                update={"provider_metadata": {**response.provider_metadata, "reused_from_checkpoint": True}}
            )
        if self._fatal:
            return self._skipped(case, side, repetition, f"run stopped: {self._fatal}")
        if self._is_cancelled():
            return self._skipped(case, side, repetition, "cancelled")
        if self._open_circuit[side]:
            return self._skipped(case, side, repetition, "circuit breaker open after repeated provider errors")
        if self.checkpoint.started(f"{self.run_id}|{key}"):
            self._warnings.append(
                f"{case.id}/{side}/{repetition}: an earlier attempt did not finish; it may have been billed"
            )
        self.checkpoint.mark_started(f"{self.run_id}|{key}")
        adapter = self.adapter(target.provider)
        request = self._requests[(side, case.id)]
        rounds: list[NormalizedResponse] = []
        raws: list[dict[str, Any]] = []
        round_latencies: list[float] = []
        attempts = 0
        cost = Decimal(0)
        request_id: str | None = None
        started_at = utcnow()
        assert self._guard is not None
        for round_index in range(self.config.request_policy.max_tool_rounds + 1):
            try:
                body, rid, latency, tries, reservation = await self._send(side, target, adapter, request)
            except BudgetExceededError as exc:
                self._stop_reason = self._stop_reason or str(exc)
                if not rounds:
                    return self._skipped(case, side, repetition, f"limit reached: {exc}")
                self._warnings.append(f"{case.id}/{side}: tool loop stopped early ({exc})")
                break
            except ProviderError as exc:
                attempts += getattr(exc, "attempts", 1)
                self._failures[side] += 1
                if self._failures[side] >= self.config.execution_limits.circuit_breaker_threshold:
                    self._open_circuit[side] = True
                if exc.kind in FATAL_KINDS:
                    self._fatal = f"{target.label}: {exc.kind} error"
                return NormalizedResponse(
                    provider=target.provider,
                    model=target.model,
                    case_id=case.id,
                    side=side,
                    repetition=repetition,
                    outcome="provider_error",
                    error=error_info(exc),
                    attempts=attempts,
                    started_at=started_at,
                    completed_at=utcnow(),
                    tool_rounds=len(rounds),
                )
            self._failures[side] = 0
            attempts += tries
            request_id = request_id or rid
            normalized = adapter.normalize_response(
                body, case_id=case.id, side=side, repetition=repetition, expects_json=self._expects_json(case)
            )
            cost += await self._guard.settle(target, reservation, normalized.usage)
            calls, results = self._apply_fixtures(case, normalized.tool_calls, round_index)
            rounds.append(normalized.model_copy(update={"tool_calls": calls}))
            raws.append(body)
            round_latencies.append(latency)
            if results is None or round_index >= self.config.request_policy.max_tool_rounds:
                break
            request = adapter.continue_request(request, body, results)
        self._executed += 1
        combined = self._combine(rounds, latency=sum(round_latencies), attempts=attempts, request_id=request_id)
        combined = combined.model_copy(
            update={
                "started_at": started_at,
                "completed_at": utcnow(),
                "provider_metadata": {**combined.provider_metadata, "estimated_cost": str(cost)},
            }
        )
        entry = RecordingEntry(
            case_id=case.id,
            side=side,
            repetition=repetition,
            provider=target.provider,
            model=target.model,
            latency_ms=sum(round_latencies),
            round_latencies_ms=round_latencies,
            attempts=attempts,
            request_id=request_id,
            recorded_at=utcnow(),
            rounds=raws,
        )
        self.recorder.add(entry)
        self.checkpoint.put(f"{self.run_id}|{key}", combined, entry.model_dump(mode="json"))
        return combined

    # ----------------------------------------------------------------------------- execution
    def _authorize_live(self, allow_live: bool, budget: Decimal | None) -> None:
        if not allow_live:
            raise LiveModeNotAuthorizedError(
                "live evaluation sends paid requests; pass allow_live=True (CLI: --authorize-live) to authorize it"
            )
        if budget is None or budget <= 0:
            raise LiveModeNotAuthorizedError("live evaluation needs a positive budget_usd spending ceiling")
        pricing = self.config.pricing_snapshot
        if pricing is None:
            raise ConfigurationError("live evaluation with a budget needs a pricing snapshot")
        for side in ("source", "target"):
            target = self._target(side)
            for case in self.dataset.cases:
                request = self._requests[(side, case.id)]
                limit = request.get("max_tokens" if target.provider == "anthropic" else "max_output_tokens")
                if not isinstance(limit, int):
                    raise ConfigurationError(
                        f"{side}: set request_policy.max_output_tokens so every live request has a bounded output"
                    )
            check_credentials(target.provider)

    async def arun(
        self,
        mode: Mode = "offline",
        *,
        budget_usd: float | Decimal | str | None = None,
        max_requests: int | None = None,
        repetitions: int | None = None,
        allow_live: bool = False,
        cancel: Callable[[], bool] | Any = None,
    ) -> EvaluationReport:
        if mode not in ("offline", "live"):
            raise ConfigurationError("mode must be 'offline' or 'live'")
        limits = self.config.execution_limits
        reps = repetitions or limits.repetitions
        if cancel is not None:
            self._is_cancelled = cancel.is_set if hasattr(cancel, "is_set") else cancel
        started_at = utcnow()
        self._preflight()
        compatibility = check_compatibility(config=self.config)
        pricing: PricingSnapshot | None = self.config.pricing_snapshot
        if mode == "offline" and self.recordings is None:
            raise ConfigurationError("offline evaluation needs recorded responses (recordings=...)")
        if mode == "live":
            budget = Decimal(str(budget_usd)) if budget_usd is not None else limits.budget_usd
            self._authorize_live(allow_live, budget)
            default_cap = 2 * len(self.dataset.cases) * reps * (self.config.request_policy.max_tool_rounds + 1)
            self._guard = SpendGuard(
                budget_usd=budget,
                max_requests=max_requests or limits.max_requests or default_cap,
                max_total_tokens=limits.max_total_tokens,
                retry_budget=limits.retry_budget,
                pricing=pricing,
            )
            if limits.require_pricing_for_budget:
                self._guard.require_pricing([self.config.source, self.config.target])
            for provider in {self.config.source.provider, self.config.target.provider}:
                self._limiters[provider] = _RateLimiter(limits.requests_per_minute.get(provider))
                self._provider_sem[provider] = asyncio.Semaphore(limits.concurrency)

        jobs = self._jobs(reps)
        total = len(jobs)
        semaphore = asyncio.Semaphore(limits.concurrency if mode == "live" else 64)
        done = 0
        pairs: list[PairedCaseResult | None] = [None] * total
        execution_counter = 0

        async def run_job(index: int, case: TestCase, rep: int, sides: tuple[Side, Side]) -> None:
            nonlocal done, execution_counter
            async with semaphore:
                side_results: dict[str, SideCaseResult] = {}
                for side in sides:
                    execution_counter += 1
                    order_index = execution_counter
                    if mode == "live":
                        response = await self._live(case, side, rep)
                    else:
                        response = self._replay(case, side, rep)
                    response = response.model_copy(update={"execution_index": order_index})
                    side_results[side] = evaluate_response(case, response, self.config.request_policy)
                source, target = side_results["source"], side_results["target"]
                pairs[index] = PairedCaseResult(
                    case_id=case.id,
                    repetition=rep,
                    tags=case.tags,
                    priority=case.priority,
                    source=source,
                    target=target,
                    classification=classify_pair(source, target),
                )
                done += 1
                if self.progress:
                    self.progress(done, total)

        try:
            await asyncio.gather(*(run_job(i, case, rep, sides) for i, (case, rep, sides) in enumerate(jobs)))
        finally:
            for adapter in self.adapters.values():
                await adapter.aclose()
        results = [p for p in pairs if p is not None]
        results.sort(key=lambda p: (p.case_id, p.repetition))
        return self._build_report(mode, results, compatibility, started_at, reps, pricing)

    def run(self, mode: Mode = "offline", **kwargs: Any) -> EvaluationReport:
        """Synchronous wrapper around :meth:`arun`."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.arun(mode, **kwargs))
        raise RuntimeError("an event loop is running; use 'await runner.arun(...)' instead")

    # ------------------------------------------------------------------------------- report
    def _build_report(
        self,
        mode: Mode,
        results: list[PairedCaseResult],
        compatibility: CompatibilityReport,
        started_at: Any,
        reps: int,
        pricing: PricingSnapshot | None,
    ) -> EvaluationReport:
        source_results = [p.source for p in results]
        target_results = [p.target for p in results]
        source_summary = summarize_side(
            source_results, target=self.config.source, dataset=self.dataset, pricing=pricing
        )
        target_summary = summarize_side(
            target_results, target=self.config.target, dataset=self.dataset, pricing=pricing
        )
        comparison = compare_pairs(
            results,
            source=self.config.source,
            target=self.config.target,
            pricing=pricing,
            source_passed=source_summary.passed,
            target_passed=target_summary.passed,
            min_pairs=self.min_pairs,
            min_latency_samples=self.min_latency_samples,
        )
        skipped = sum(1 for p in results for s in (p.source, p.target) if s.response.outcome == "skipped")
        if self._fatal:
            status, stop = "failed", self._fatal
        elif self._is_cancelled():
            status, stop = "cancelled", "cancelled"
        elif skipped:
            status, stop = "incomplete", self._stop_reason or f"{skipped} response(s) were not obtained"
        else:
            status, stop = "completed", None
        warnings = list(dict.fromkeys(self._warnings))
        if comparison.mcnemar and not comparison.mcnemar.conclusive:
            warnings.append(f"Pass-rate comparison is statistically weak: {comparison.mcnemar.note}.")
        if comparison.latency and not comparison.latency.conclusive and comparison.latency.note:
            warnings.append(f"Latency: {comparison.latency.note}.")
        if mode == "offline" and any(p.source.response.latency_ms is None for p in results):
            warnings.append("Some recordings have no latency; latency statistics cover recorded values only.")
        if self._guard and self._guard.state.unpriced_usage:
            warnings.append("Some usage could not be priced; spending used pessimistic reservations.")
        if pricing is None:
            warnings.append("No pricing snapshot configured; cost was not estimated.")
        adapter = self.config.prompt_adapter
        provenance = Provenance(
            package_version=__version__,
            python_version=platform.python_version(),
            sdk_versions=sdk_versions(),
            mode=mode,
            started_at=started_at,
            completed_at=utcnow(),
            migration_name=self.config.name,
            config_version=self.config.version,
            config_fingerprint=self.config.fingerprint(),
            dataset_name=self.dataset.name,
            dataset_version=self.dataset.version,
            dataset_fingerprint=self.dataset.fingerprint(),
            case_count=len(self.dataset.cases),
            evaluator_versions=evaluator_versions(),
            prompt_adaptation=f"{adapter.id}@{adapter.version}" if adapter else None,
            source_request={
                "provider": self.config.source.provider,
                "model": self.config.source.model,
                "api_family": self.config.source.api_family,
                "request_parameters": self.config.source.request_parameters,
            },
            target_request={
                "provider": self.config.target.provider,
                "model": self.config.target.model,
                "api_family": self.config.target.api_family,
                "request_parameters": self.config.target.request_parameters,
            },
            retry_policy={
                "source_max_retries": self.config.source.max_retries,
                "target_max_retries": self.config.target.max_retries,
                "retry_budget": self.config.execution_limits.retry_budget,
                "sdk_retries": 0,
            },
            concurrency={
                "concurrency": self.config.execution_limits.concurrency,
                "requests_per_minute": self.config.execution_limits.requests_per_minute,
            },
            execution_order=self.config.execution_limits.order,
            seed=self.config.execution_limits.seed,
            repetitions=reps,
            pricing_snapshot=pricing.label if pricing else None,
            recordings_fingerprint=self.recordings.fingerprint() if self.recordings and mode == "offline" else None,
            content_capture=self.content_capture,
            notes=["Model responses are not deterministic; repeated runs can differ even with a seed."],
        )
        captured = [self._capture(p) for p in results]
        report = EvaluationReport(
            run_id=self.run_id,
            migration_name=self.config.name,
            mode=mode,
            status=status,
            stop_reason=stop,
            source=self.config.source.label,
            target=self.config.target.label,
            compatibility=compatibility,
            results=captured,
            source_summary=source_summary,
            target_summary=target_summary,
            comparison=comparison,
            warnings=warnings,
            limits=self._guard.snapshot() if self._guard else {},
            provenance=provenance,
        )
        return seal(report)

    def _capture(self, pair: PairedCaseResult) -> PairedCaseResult:
        if self.content_capture == "full":
            return pair
        level = self.content_capture

        def side(result: SideCaseResult) -> SideCaseResult:
            evaluations = [
                e.model_copy(
                    update={
                        "observed": scrub_observed(e.observed, level),
                        "expected": scrub_observed(e.expected, level) if level == "metadata_only" else e.expected,
                    }
                )
                for e in result.evaluations
            ]
            return result.model_copy(
                update={"response": apply_capture(result.response, level), "evaluations": evaluations}
            )

        return pair.model_copy(update={"source": side(pair.source), "target": side(pair.target)})

    def recordings_set(self) -> RecordingSet:
        return self.recorder.to_set(description=f"{self.config.name} {self.run_id}")


def report_digest(report: EvaluationReport) -> str:
    return fingerprint(report.model_dump(mode="json", exclude={"digest"}))


def seal(report: EvaluationReport) -> EvaluationReport:
    """Attach a content digest. Any later change to the report is detectable with :func:`verify`."""
    return report.model_copy(update={"digest": report_digest(report)})


def verify(report: EvaluationReport) -> bool:
    return report.digest is not None and report.digest == report_digest(report)
