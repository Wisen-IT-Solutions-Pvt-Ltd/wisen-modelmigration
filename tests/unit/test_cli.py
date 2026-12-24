"""CLI commands and the exit-code contract (0 pass, 1 policy failed, 2 config, 3 incomplete, 4 infrastructure)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from helpers import EXAMPLES
from typer.testing import CliRunner

from wisen_modelmigration import __version__
from wisen_modelmigration.cli import app

runner = CliRunner()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    for name in (
        "migration.yaml",
        "support_dataset.json",
        "support_recordings.json",
        "pricing.example.yaml",
        "policy.yaml",
    ):
        shutil.copy(EXAMPLES / "data" / name, tmp_path / name)
    return tmp_path


def invoke(*args: str) -> object:
    return runner.invoke(app, list(args), catch_exceptions=False)


def test_version() -> None:
    result = invoke("version")
    assert result.exit_code == 0 and __version__ in result.output


def test_check_exit_codes(project: Path) -> None:
    ok = invoke("check", str(project / "migration.yaml"))
    assert ok.exit_code == 0 and "SAMPLING_PARAMETERS_UNAVAILABLE" in ok.output
    strict = invoke("check", str(project / "migration.yaml"), "--fail-on", "adaptation")
    assert strict.exit_code == 1
    as_json = invoke("check", str(project / "migration.yaml"), "--format", "json")
    assert json.loads(as_json.output)["compatibility"]["status"] == "REQUIRES_ADAPTATION"


def test_check_rejects_credentials_in_config(tmp_path: Path) -> None:
    (tmp_path / "m.yaml").write_text(
        "name: x\nsource: {provider: openai, model: a}\ntarget: {provider: openai, model: b}\n"
        "openai_api_key: sk-123456\n"
    )
    result = invoke("check", str(tmp_path / "m.yaml"))
    assert result.exit_code == 2 and "credentials" in result.output


def test_missing_and_invalid_config(tmp_path: Path) -> None:
    assert invoke("check", str(tmp_path / "missing.yaml")).exit_code == 2
    (tmp_path / "bad.yaml").write_text(
        "name: x\nsource: {provider: other, model: a}\ntarget: {provider: openai, model: b}\n"
    )
    assert invoke("check", str(tmp_path / "bad.yaml")).exit_code == 2


def test_validate_dataset(project: Path, tmp_path: Path) -> None:
    ok = invoke("validate-dataset", str(project / "support_dataset.json"), "--config", str(project / "migration.yaml"))
    assert ok.exit_code == 0 and "fingerprint sha256:" in ok.output
    (tmp_path / "bad.jsonl").write_text(
        '{"id": "a", "input": "x", "assertions": [{"type": "regex", "pattern": "(a+)+"}]}\n'
    )
    assert invoke("validate-dataset", str(tmp_path / "bad.jsonl")).exit_code == 2


def test_evaluate_offline_blocks_and_writes_reports(project: Path) -> None:
    out = project / "out"
    result = invoke(
        "evaluate",
        str(project / "migration.yaml"),
        "--output",
        str(out / "results.json"),
        "--markdown",
        str(out / "r.md"),
        "--html",
        str(out / "r.html"),
        "--junit",
        str(out / "junit.xml"),
    )
    assert result.exit_code == 1  # the example policy blocks this migration
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["assessment"]["status"] == "BLOCKED"
    assert (out / "r.md").read_text(encoding="utf-8").startswith("# wisen-modelmigration report")
    assert "<testsuites" in (out / "junit.xml").read_text(encoding="utf-8")


def test_evaluate_without_policy_and_tag_filter(project: Path) -> None:
    text = (project / "migration.yaml").read_text(encoding="utf-8").replace("policy: policy.yaml\n", "")
    (project / "migration.yaml").write_text(text, encoding="utf-8")
    result = invoke(
        "evaluate", str(project / "migration.yaml"), "--tag", "classification", "--output", str(project / "r.json")
    )
    assert result.exit_code == 0
    report = json.loads((project / "r.json").read_text(encoding="utf-8"))["report"]
    assert {r["case_id"] for r in report["results"]} == {"classify-001", "classify-002", "classify-003"}


def test_evaluate_incomplete_exit_code(project: Path) -> None:
    recs = json.loads((project / "support_recordings.json").read_text(encoding="utf-8"))
    recs["entries"] = recs["entries"][:-3]
    (project / "support_recordings.json").write_text(json.dumps(recs), encoding="utf-8")
    text = (project / "migration.yaml").read_text(encoding="utf-8").replace("policy: policy.yaml\n", "")
    (project / "migration.yaml").write_text(text, encoding="utf-8")
    result = invoke("evaluate", str(project / "migration.yaml"), "--output", str(project / "r.json"))
    assert result.exit_code == 3


def test_live_without_authorization_is_refused(project: Path) -> None:
    result = invoke(
        "evaluate",
        str(project / "migration.yaml"),
        "--mode",
        "live",
        "--budget-usd",
        "1",
        "--output",
        str(project / "r.json"),
    )
    assert result.exit_code == 2 and "--authorize-live" in result.output
    assert not (project / "r.json").exists()


def test_assess_report_and_compare(project: Path) -> None:
    out = project / "results.json"
    invoke("evaluate", str(project / "migration.yaml"), "--output", str(out))
    assessed = invoke("assess", "--run", str(out), "--policy", str(project / "policy.yaml"))
    assert assessed.exit_code == 1 and "Readiness: BLOCKED" in assessed.output
    (project / "lenient.yaml").write_text("name: lenient\nminimum_pass_rate: 0.5\nrequire_complete_run: true\n")
    lenient = invoke("assess", "--run", str(out), "--policy", str(project / "lenient.yaml"))
    assert lenient.exit_code == 0
    strict = invoke("assess", "--run", str(out), "--policy", str(project / "lenient.yaml"), "--strict-warnings")
    assert strict.exit_code == 1
    md = invoke("report", "--run", str(out), "--format", "markdown")
    assert md.exit_code == 0 and "Request compatibility" in md.output
    html_path = project / "r.html"
    assert invoke("report", "--run", str(out), "--format", "html", "--output", str(html_path)).exit_code == 0
    cmp = invoke("compare", "--baseline", str(out), "--candidate", str(out), "--fail-on-regression")
    assert cmp.exit_code == 0 and "0 regression(s)" in cmp.output


def test_assess_detects_tampered_report(project: Path) -> None:
    out = project / "results.json"
    invoke("evaluate", str(project / "migration.yaml"), "--output", str(out))
    data = json.loads(out.read_text(encoding="utf-8"))
    data["report"]["target_summary"]["pass_rate"] = 1.0
    out.write_text(json.dumps(data), encoding="utf-8")
    result = invoke("assess", "--run", str(out), "--policy", str(project / "policy.yaml"))
    assert result.exit_code == 2 and "digest" in result.output


def test_github_output(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    result = invoke("evaluate", str(project / "migration.yaml"), "--output", str(project / "r.json"), "--github")
    assert "::error" in result.output
    assert "### Migration" in summary.read_text(encoding="utf-8")


def test_init_and_pricing_template(tmp_path: Path) -> None:
    result = invoke("init", str(tmp_path / "starter"))
    assert result.exit_code == 0 and (tmp_path / "starter" / "migration.yaml").exists()
    assert invoke("validate-dataset", str(tmp_path / "starter" / "dataset.jsonl")).exit_code == 0
    template = invoke("pricing-template", str(tmp_path / "starter" / "migration.yaml"))
    assert template.exit_code == 0 and "input_per_million: null" in template.output
    again = invoke("init", str(tmp_path / "starter"))
    assert "created" not in again.output  # existing files are never overwritten


def test_generate_secret_and_db_upgrade(tmp_path: Path) -> None:
    secret = invoke("generate-secret").output.strip()
    assert len(secret) >= 48
    url = f"sqlite:///{(tmp_path / 'cli.db').as_posix()}"
    assert "0001" in invoke("db", "upgrade", "--database-url", url).output
    assert "0001" in invoke("db", "current", "--database-url", url).output
