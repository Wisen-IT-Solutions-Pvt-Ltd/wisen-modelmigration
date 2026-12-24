"""Latency summaries and paired latency comparison."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from .statistics import mean, percentile

DEFAULT_MIN_LATENCY_SAMPLES = 20


class LatencyStats(BaseModel):
    model_config = ConfigDict(frozen=True)

    count: int
    mean_ms: float | None = None
    median_ms: float | None = None
    p90_ms: float | None = None
    p95_ms: float | None = None
    min_ms: float | None = None
    max_ms: float | None = None
    percentile_method: str = "linear interpolation (Hyndman-Fan type 7)"


def latency_stats(values: Sequence[float]) -> LatencyStats:
    data = [float(v) for v in values if v is not None]
    if not data:
        return LatencyStats(count=0)
    return LatencyStats(
        count=len(data),
        mean_ms=mean(data),
        median_ms=percentile(data, 50),
        p90_ms=percentile(data, 90),
        p95_ms=percentile(data, 95),
        min_ms=min(data),
        max_ms=max(data),
    )


class LatencyComparison(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: LatencyStats
    target: LatencyStats
    paired_samples: int
    median_paired_difference_ms: float | None = None  # target - source, per paired request
    median_change_percent: float | None = None  # target median vs source median
    p95_change_percent: float | None = None
    conclusive: bool
    note: str | None = None


def _pct(new: float | None, old: float | None) -> float | None:
    if new is None or old is None or old == 0:
        return None
    return (new - old) / old * 100.0


def compare_latency(
    pairs: Sequence[tuple[float | None, float | None]], *, min_samples: int = DEFAULT_MIN_LATENCY_SAMPLES
) -> LatencyComparison:
    """Compare latency over paired requests (source, target) of the same case and repetition."""
    source_values = [s for s, _ in pairs if s is not None]
    target_values = [t for _, t in pairs if t is not None]
    paired = [(s, t) for s, t in pairs if s is not None and t is not None]
    source = latency_stats(source_values)
    target = latency_stats(target_values)
    diffs = [t - s for s, t in paired]
    conclusive = len(paired) >= min_samples
    return LatencyComparison(
        source=source,
        target=target,
        paired_samples=len(paired),
        median_paired_difference_ms=percentile(diffs, 50),
        median_change_percent=_pct(target.median_ms, source.median_ms),
        p95_change_percent=_pct(target.p95_ms, source.p95_ms),
        conclusive=conclusive,
        note=None
        if conclusive
        else (
            "no paired latency measurements"
            if not paired
            else f"only {len(paired)} paired latency samples (minimum {min_samples}); treat as indicative only"
        ),
    )
