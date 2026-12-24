"""Synthetic workload measurements (run with: pytest -m performance -s).

These print measured timings for this machine; they are not performance claims.
"""

from __future__ import annotations

import time
import tracemalloc

import pytest
from helpers import an_text, config, dataset, oa_text, rec, recordings

from wisen_modelmigration import MigrationRunner, assess_migration, compare_runs
from wisen_modelmigration.reports import render_html, render_markdown

pytestmark = pytest.mark.performance
N = 2000


def _workload(n: int) -> tuple[object, object]:
    cases = [
        {
            "id": f"c{i}",
            "input": f"Classify ticket {i}",
            "expected_output": "billing",
            "match": "case_insensitive",
            "tags": [f"t{i % 7}"],
        }
        for i in range(n)
    ]
    entries = []
    for i in range(n):
        entries.append(rec(f"c{i}", "source", oa_text("billing"), latency=500 + i % 300))
        entries.append(rec(f"c{i}", "target", an_text("billing" if i % 17 else "shipping"), latency=520 + i % 280))
    return dataset(*cases), recordings(entries)


def test_offline_evaluation_throughput() -> None:
    ds, recs = _workload(N)
    started = time.perf_counter()
    report = MigrationRunner(config(), ds, recordings=recs).run("offline")
    elapsed = time.perf_counter() - started
    assert report.comparison.paired_cases == N
    tracemalloc.start()
    MigrationRunner(config(), ds, recordings=recs).run("offline")
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(
        f"\noffline evaluation: {N} paired cases in {elapsed:.2f}s ({N / elapsed:.0f} pairs/s); peak traced memory {peak / 1e6:.1f} MB (separate traced run)"
    )

    started = time.perf_counter()
    assessment = assess_migration(report, {"minimum_pass_rate": 0.9})
    md = render_markdown(report, assessment)
    html = render_html(report, assessment)
    print(
        f"assessment + markdown + html reports: {time.perf_counter() - started:.2f}s ({len(md) // 1024} KB md, {len(html) // 1024} KB html)"
    )

    started = time.perf_counter()
    comparison = compare_runs(report, report)
    print(f"run comparison over {comparison.compared_cases} cases: {time.perf_counter() - started:.2f}s")
