"""Statistics with documented methods.

* Percentiles: linear interpolation between closest ranks (Hyndman & Fan definition 7, the
  default of NumPy and R). ``p`` is in ``[0, 100]``.
* Proportion intervals: Wilson score interval (Wilson 1927), which behaves well for small
  samples and for rates near 0 or 1.
* Paired pass/fail comparison: exact two-sided McNemar test (binomial test on the discordant
  pairs). It only uses pairs where both sides produced a PASS/FAIL verdict.

Results are labelled *inconclusive* when the sample is below the configured minimum. A
difference is never called significant without a test result below ``alpha``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

Z_95 = 1.959963984540054


def percentile(values: Sequence[float], p: float) -> float | None:
    if not values:
        return None
    if not 0 <= p <= 100:
        raise ValueError("p must be between 0 and 100")
    data = sorted(values)
    if len(data) == 1:
        return float(data[0])
    rank = (len(data) - 1) * (p / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(data[low])
    return float(data[low] + (data[high] - data[low]) * (rank - low))


def mean(values: Sequence[float]) -> float | None:
    return float(sum(values) / len(values)) if values else None


def variance(values: Sequence[float]) -> float | None:
    """Sample variance (n - 1). ``None`` for fewer than two values."""
    if len(values) < 2:
        return None
    m = sum(values) / len(values)
    return float(sum((v - m) ** 2 for v in values) / (len(values) - 1))


class Interval(BaseModel):
    model_config = ConfigDict(frozen=True)
    low: float
    high: float
    method: str = "wilson"
    confidence: float = 0.95


def wilson_interval(successes: int, total: int, z: float = Z_95) -> Interval | None:
    if total <= 0:
        return None
    if successes < 0 or successes > total:
        raise ValueError("successes must be between 0 and total")
    phat = successes / total
    denom = 1 + z * z / total
    centre = (phat + z * z / (2 * total)) / denom
    margin = (z / denom) * math.sqrt(phat * (1 - phat) / total + z * z / (4 * total * total))
    return Interval(low=max(0.0, centre - margin), high=min(1.0, centre + margin))


def _binom_two_sided(k: int, n: int) -> float:
    """Exact two-sided binomial test p-value for p = 0.5."""
    if n == 0:
        return 1.0
    k = min(k, n - k)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2**n)
    return min(1.0, 2 * tail)


class McNemarResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    pairs: int
    source_only_pass: int  # source PASS, target FAIL
    target_only_pass: int  # source FAIL, target PASS
    p_value: float | None
    significant: bool
    conclusive: bool
    method: str = "exact McNemar (two-sided binomial on discordant pairs)"
    note: str | None = None


def mcnemar(
    source_only_pass: int, target_only_pass: int, pairs: int, *, alpha: float = 0.05, min_pairs: int = 10
) -> McNemarResult:
    discordant = source_only_pass + target_only_pass
    if pairs < min_pairs:
        return McNemarResult(
            pairs=pairs,
            source_only_pass=source_only_pass,
            target_only_pass=target_only_pass,
            p_value=None,
            significant=False,
            conclusive=False,
            note=f"fewer than {min_pairs} paired verdicts; no significance test was run",
        )
    p = _binom_two_sided(source_only_pass, discordant) if discordant else 1.0
    return McNemarResult(
        pairs=pairs,
        source_only_pass=source_only_pass,
        target_only_pass=target_only_pass,
        p_value=p,
        significant=p < alpha,
        conclusive=True,
        note=None if discordant else "no discordant pairs: the two sides agreed on every paired verdict",
    )
