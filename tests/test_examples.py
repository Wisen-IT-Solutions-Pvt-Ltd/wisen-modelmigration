"""Every documented example runs offline, without credentials."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
SCRIPTS = sorted(p.name for p in EXAMPLES.glob("*.py"))


@pytest.mark.parametrize("script", SCRIPTS)
def test_example_runs(script: str, tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPENAI_", "ANTHROPIC_"))}
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(  # noqa: S603 - our own example scripts
        [sys.executable, str(EXAMPLES / script)], capture_output=True, text=True, env=env, timeout=120, cwd=tmp_path
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip()


def test_example_data_is_reproducible(tmp_path: Path) -> None:
    import shutil

    data = EXAMPLES / "data"
    copy = tmp_path / "data"
    shutil.copytree(data, copy)
    subprocess.run([sys.executable, str(copy / "build_example.py")], check=True, capture_output=True, timeout=60)  # noqa: S603
    for name in ("support_dataset.json", "support_recordings.json"):
        assert (copy / name).read_text(encoding="utf-8") == (data / name).read_text(encoding="utf-8")
