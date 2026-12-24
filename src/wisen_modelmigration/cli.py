"""``wisen-migrate`` command-line interface.

Exit codes (stable contract for CI):

    0  success / policy passed (READY or READY_WITH_WARNINGS)
    1  policy failed (BLOCKED), compatibility gate failed, or regressions found with --fail-on-regression
    2  configuration, dataset or usage error
    3  evaluation incomplete or readiness INCONCLUSIVE
    4  infrastructure or provider error (authentication, missing SDK, fatal provider failure)
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, NoReturn

import typer

from . import __version__
from .exceptions import (
    BudgetExceededError,
    ConfigurationError,
    DatasetError,
    LiveModeNotAuthorizedError,
    MigrationError,
    PricingError,
    ProviderError,
    UnsupportedComparisonError,
    ValidationError,
)

EXIT_OK, EXIT_POLICY_FAILED, EXIT_CONFIG, EXIT_INCOMPLETE, EXIT_INFRA = 0, 1, 2, 3, 4

app = typer.Typer(
    name="wisen-migrate",
    help="Test your model migration before your users do. Exit codes: 0 pass, 1 policy failed, "
    "2 configuration error, 3 incomplete/inconclusive, 4 infrastructure error.",
    no_args_is_help=True,
    add_completion=False,
)
db_app = typer.Typer(help="Database schema management (server mode).", no_args_is_help=True)
app.add_typer(db_app, name="db")


def _echo(text: str, *, err: bool = False) -> None:
    typer.echo(text, err=err)


def _fail(code: int, message: str) -> NoReturn:
    _echo(f"error: {message}", err=True)
    raise typer.Exit(code)


def _guard(fn: Callable[[], int | None]) -> None:
    try:
        code = fn()
    except typer.Exit:
        raise
    except (ConfigurationError, DatasetError, PricingError, ValidationError, UnsupportedComparisonError) as exc:
        _fail(EXIT_CONFIG, f"{exc.code}: {exc}")
    except LiveModeNotAuthorizedError as exc:
        _fail(EXIT_CONFIG, str(exc))
    except BudgetExceededError as exc:
        _fail(EXIT_INCOMPLETE, str(exc))
    except ProviderError as exc:
        _fail(EXIT_INFRA, f"{exc.kind}: {exc}")
    except MigrationError as exc:
        _fail(EXIT_INFRA, f"{exc.code}: {exc}")
    except FileNotFoundError as exc:
        _fail(EXIT_CONFIG, f"file not found: {exc.filename}")
    raise typer.Exit(code or EXIT_OK)


def _write(path: Path | None, text: str) -> None:
    if path is None:
        _echo(text)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        _echo(f"wrote {path}", err=True)


def _github(report: Any, assessment: Any) -> None:
    from .reports import github_annotations, github_summary

    for line in github_annotations(report, assessment):
        _echo(line)
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(github_summary(report, assessment))


def _readiness_exit(assessment: Any) -> int:
    from .models.policies import ReadinessStatus

    return {
        ReadinessStatus.READY: EXIT_OK,
        ReadinessStatus.READY_WITH_WARNINGS: EXIT_OK,
        ReadinessStatus.BLOCKED: EXIT_POLICY_FAILED,
        ReadinessStatus.INCONCLUSIVE: EXIT_INCOMPLETE,
    }[assessment.status]


class FailOn(StrEnum):
    incompatible = "incompatible"
    adaptation = "adaptation"
    unknown = "unknown"
    never = "never"


class OutFormat(StrEnum):
    text = "text"
    json = "json"
    markdown = "markdown"
    html = "html"
    junit = "junit"
    github = "github"


@app.command()
def version() -> None:
    """Print the package version."""
    _echo(__version__)


@app.command()
def check(
    config: Path = typer.Argument(..., help="Migration file (YAML or JSON)."),
    output_format: str = typer.Option("text", "--format", help="text or json"),
    fail_on: FailOn = typer.Option(FailOn.incompatible, help="Lowest compatibility status that fails the command."),
) -> None:
    """Analyze request compatibility between the source and target configuration (offline)."""

    def run() -> int:
        from .compatibility.analyzer import CompatibilityStatus, check_compatibility
        from .compatibility.prompts import assess_config_prompts
        from .config import load_project

        project = load_project(config)
        report = check_compatibility(config=project.config)
        prompts = assess_config_prompts(project.config)
        if output_format == "json":
            _echo(
                json.dumps(
                    {"compatibility": report.model_dump(mode="json"), "prompts": prompts.model_dump(mode="json")},
                    indent=2,
                )
            )
        else:
            _echo(report.render_text())
            for f in prompts.findings:
                _echo(
                    f"[PROMPT {f.severity.upper()}] {f.code}: {f.message}"
                    + (f" ({', '.join(f.evidence)})" if f.evidence else "")
                )
        order = {
            FailOn.incompatible: {CompatibilityStatus.INCOMPATIBLE},
            FailOn.adaptation: {CompatibilityStatus.INCOMPATIBLE, CompatibilityStatus.REQUIRES_ADAPTATION},
            FailOn.unknown: {
                CompatibilityStatus.INCOMPATIBLE,
                CompatibilityStatus.REQUIRES_ADAPTATION,
                CompatibilityStatus.UNKNOWN,
            },
            FailOn.never: set(),
        }[fail_on]
        return EXIT_POLICY_FAILED if report.status in order else EXIT_OK

    _guard(run)


@app.command("validate-dataset")
def validate_dataset_cmd(
    dataset: Path = typer.Argument(..., help="Dataset file (.json, .jsonl, .yaml, .csv)."),
    config: Path | None = typer.Option(
        None, help="Migration file, to check tools and schemas against its request policy."
    ),
) -> None:
    """Validate a dataset and print its fingerprint."""

    def run() -> int:
        from .config import load_project
        from .datasets.loader import load_dataset
        from .datasets.validator import validate_dataset

        ds = load_dataset(dataset)
        policy = load_project(config).config.request_policy if config else None
        problems = validate_dataset(ds, policy)
        for p in problems:
            _echo(f"[{p.severity}] {p.case_id or '-'}: {p.message}")
        _echo(f"{ds.name}@{ds.version}: {len(ds.cases)} cases, fingerprint {ds.fingerprint()}")
        return EXIT_CONFIG if any(p.severity == "error" for p in problems) else EXIT_OK

    _guard(run)


@app.command()
def evaluate(
    config: Path = typer.Argument(..., help="Migration file (YAML or JSON)."),
    mode: str = typer.Option("offline", help="offline (recorded responses) or live (paid API calls)."),
    dataset: Path | None = typer.Option(None, help="Dataset file; overrides the migration file."),
    recordings: Path | None = typer.Option(
        None, help="Recorded responses for offline mode; overrides the migration file."
    ),
    output: Path = typer.Option(Path("migration-results/results.json"), "--output", "-o", help="JSON report path."),
    policy: Path | None = typer.Option(None, help="Readiness policy; defaults to the one in the migration file."),
    markdown: Path | None = typer.Option(None, help="Also write a Markdown report."),
    html: Path | None = typer.Option(None, help="Also write an HTML report."),
    junit: Path | None = typer.Option(None, help="Also write JUnit XML."),
    github: bool = typer.Option(False, help="Emit GitHub Actions annotations and a step summary."),
    tags: list[str] = typer.Option([], "--tag", help="Only evaluate cases with this tag (repeatable)."),
    repetitions: int | None = typer.Option(None, min=1, max=100),
    budget_usd: str | None = typer.Option(None, help="Live mode spending ceiling (USD)."),
    max_requests: int | None = typer.Option(None, min=1, help="Live mode request ceiling (all attempts)."),
    authorize_live: bool = typer.Option(False, "--authorize-live", help="Required to send paid live requests."),
    record_to: Path | None = typer.Option(
        None, help="Live mode: save raw responses for later offline replay (sensitive)."
    ),
    checkpoint: Path | None = typer.Option(
        None, help="Live mode: JSONL checkpoint so a rerun reuses completed requests."
    ),
    run_id: str | None = typer.Option(None, help="Run ID (reuse it with --checkpoint to resume)."),
    content_capture: str = typer.Option("redacted", help="full, redacted or metadata_only (what the report keeps)."),
) -> None:
    """Run a paired evaluation and write the evidence. Exits by readiness when a policy is available."""

    def run() -> int:
        from .config import load_policy, load_project
        from .datasets.loader import load_dataset
        from .evaluation.checkpoint import JsonlCheckpoint
        from .evaluation.runner import MigrationRunner
        from .migration.assessment import assess_migration
        from .reports import render_html, render_json, render_junit, render_markdown, render_summary

        if mode not in ("offline", "live"):
            raise ConfigurationError("--mode must be offline or live")
        project = load_project(config)
        ds_path = dataset or project.dataset_path
        if ds_path is None:
            raise ConfigurationError("no dataset: pass --dataset or set 'dataset' in the migration file")
        ds = load_dataset(ds_path)
        if tags:
            ds = ds.filter(tags=tags)
        rec = recordings or project.recordings_path
        runner = MigrationRunner(
            project.config,
            ds,
            recordings=rec if mode == "offline" else None,
            checkpoint=JsonlCheckpoint(checkpoint) if checkpoint else None,
            content_capture=content_capture,  # type: ignore[arg-type]
            run_id=run_id,
            progress=(lambda d, t: _echo(f"  {d}/{t}", err=True)) if mode == "live" else None,
        )
        report = runner.run(
            mode,  # type: ignore[arg-type]
            budget_usd=Decimal(budget_usd) if budget_usd else None,
            max_requests=max_requests,
            repetitions=repetitions,
            allow_live=authorize_live,
        )
        if record_to is not None and mode == "live":
            runner.recordings_set().save(record_to)
            _echo(f"wrote {record_to} (contains prompts and outputs; store it securely)", err=True)
        pol = load_policy(policy) if policy else project.config.evaluation_policy
        assessment = assess_migration(report, pol) if pol is not None else None
        _write(output, render_json(report, assessment))
        if markdown:
            _write(markdown, render_markdown(report, assessment))
        if html:
            _write(html, render_html(report, assessment))
        if junit:
            _write(junit, render_junit(report, assessment))
        _echo(render_summary(report, assessment), err=True)
        if github:
            _github(report, assessment)
        if report.status == "failed":
            return EXIT_INFRA
        if assessment is not None:
            return _readiness_exit(assessment)
        return EXIT_INCOMPLETE if report.status != "completed" else EXIT_OK

    _guard(run)


@app.command()
def assess(
    run: Path = typer.Option(..., "--run", help="JSON report from 'evaluate'."),
    policy: Path = typer.Option(..., "--policy", help="Readiness policy (YAML or JSON)."),
    output_format: OutFormat = typer.Option(OutFormat.text, "--format"),
    output: Path | None = typer.Option(None, "--output", "-o"),
    strict_warnings: bool = typer.Option(False, help="Treat READY_WITH_WARNINGS as a failure (exit 1)."),
) -> None:
    """Assess a stored evaluation report against a readiness policy."""

    def go() -> int:
        from .config import load_policy
        from .evaluation.runner import verify
        from .migration.assessment import assess_migration
        from .models.policies import ReadinessStatus
        from .reports import render
        from .reports.json import load_report

        report, _ = load_report(run)
        if not verify(report):
            raise ValidationError("the report digest does not match its content (modified after it was sealed)")
        assessment = assess_migration(report, load_policy(policy))
        if output_format == OutFormat.json:
            text = assessment.model_dump_json(indent=2)
        elif output_format == OutFormat.github:
            _github(report, assessment)
            text = f"readiness: {assessment.status.value}"
        else:
            text = (
                render(report, output_format.value, assessment)
                if output_format != OutFormat.text
                else _assessment_text(assessment)
            )
        _write(output, text)
        code = _readiness_exit(assessment)
        if strict_warnings and assessment.status == ReadinessStatus.READY_WITH_WARNINGS:
            code = EXIT_POLICY_FAILED
        return code

    _guard(go)


def _assessment_text(assessment: Any) -> str:
    lines = [f"Readiness: {assessment.status.value}"]
    for c in assessment.criteria:
        if c.status != "not_configured":
            lines.append(f"  [{c.status}] {c.name}: {c.message}")
    lines += [f"  warning: {w}" for w in assessment.warnings]
    lines += [f"  next: {r}" for r in assessment.recommendations]
    return "\n".join(lines)


@app.command()
def compare(
    baseline: Path = typer.Option(..., help="Baseline JSON report."),
    candidate: Path = typer.Option(..., help="Candidate JSON report."),
    side: str = typer.Option("target", help="source or target"),
    allow_dataset_change: bool = typer.Option(False, help="Compare runs over different datasets (matching case IDs)."),
    mapping: Path | None = typer.Option(None, help="JSON object mapping candidate case IDs to baseline case IDs."),
    output: Path | None = typer.Option(None, "--output", "-o"),
    fail_on_regression: bool = typer.Option(False, help="Exit 1 when any case regressed."),
) -> None:
    """Compare two evaluation runs and report regressions and improvements."""

    def go() -> int:
        from .migration.regression import compare_runs
        from .reports.json import load_report

        base, _ = load_report(baseline)
        cand, _ = load_report(candidate)
        case_mapping = json.loads(mapping.read_text(encoding="utf-8")) if mapping else None
        if side not in ("source", "target"):
            raise ConfigurationError("--side must be source or target")
        result = compare_runs(
            base,
            cand,
            side="source" if side == "source" else "target",
            case_mapping=case_mapping,
            allow_dataset_change=allow_dataset_change,
        )
        _write(output, result.model_dump_json(indent=2))
        _echo(
            f"{len(result.regressions)} regression(s), {len(result.improvements)} improvement(s), "
            f"{result.unchanged} unchanged, {len(result.inconclusive)} inconclusive",
            err=True,
        )
        for note in result.notes:
            _echo(f"note: {note}", err=True)
        return EXIT_POLICY_FAILED if fail_on_regression and result.regressions else EXIT_OK

    _guard(go)


@app.command()
def report(
    run: Path = typer.Option(..., "--run", help="JSON report from 'evaluate'."),
    output_format: OutFormat = typer.Option(OutFormat.markdown, "--format"),
    output: Path | None = typer.Option(None, "--output", "-o"),
) -> None:
    """Render a stored JSON report as Markdown, HTML, JUnit XML, GitHub output or text."""

    def go() -> int:
        from .reports import render
        from .reports.json import load_report

        rep, assessment = load_report(run)
        if output_format == OutFormat.github:
            _github(rep, assessment)
            return EXIT_OK
        _write(output, render(rep, output_format.value, assessment))
        return EXIT_OK

    _guard(go)


@app.command("pricing-template")
def pricing_template(config: Path = typer.Argument(..., help="Migration file.")) -> None:
    """Print a pricing snapshot template (all rates empty) for the source and target models."""

    def go() -> int:
        import yaml

        from .config import load_project
        from .metrics.pricing import PricingSnapshot

        cfg = load_project(config).config
        _echo(yaml.safe_dump(PricingSnapshot.template([cfg.source.label, cfg.target.label]), sort_keys=False))
        return EXIT_OK

    _guard(go)


@app.command()
def init(directory: Path = typer.Argument(Path("."), help="Where to create the starter files.")) -> None:
    """Create a starter migration file, dataset, policy and pricing template."""

    def go() -> int:
        from .scaffold import write_starter

        for path in write_starter(directory):
            _echo(f"created {path}")
        return EXIT_OK

    _guard(go)


# ------------------------------------------------------------------------------ server mode


@app.command("generate-secret")
def generate_secret() -> None:
    """Print a random secret for WMM_SECRET_KEY."""
    _echo(secrets.token_urlsafe(48))


@db_app.command("upgrade")
def db_upgrade(database_url: str | None = typer.Option(None, envvar="WMM_DATABASE_URL")) -> None:
    """Apply database migrations."""

    def go() -> int:
        from .storage.database import Database

        db = Database(database_url or "sqlite:///./modelmigration.db")
        try:
            db.upgrade()
            _echo(f"schema at revision {db.current_revision()}")
        finally:
            db.dispose()
        return EXIT_OK

    _guard(go)


@db_app.command("current")
def db_current(database_url: str | None = typer.Option(None, envvar="WMM_DATABASE_URL")) -> None:
    """Show the current schema revision."""

    def go() -> int:
        from .storage.database import Database

        db = Database(database_url or "sqlite:///./modelmigration.db")
        try:
            _echo(str(db.current_revision()))
        finally:
            db.dispose()
        return EXIT_OK

    _guard(go)


@app.command("create-admin")
def create_admin(
    email: str = typer.Option(...),
    organization: str = typer.Option(..., help="Organization slug (created if missing)."),
    project: str = typer.Option("default", help="First project slug (created if missing)."),
    password: str = typer.Option(..., prompt=True, hide_input=True, confirmation_prompt=True),
) -> None:
    """Create an organization administrator (server mode)."""

    def go() -> int:
        from .settings import Settings
        from .storage.database import Database
        from .storage.repositories import AccountsRepository

        settings = Settings.from_env()
        db = Database(settings.database_url)
        db.upgrade()
        accounts = AccountsRepository(db, settings.secret_key)
        org_id = accounts.get_organization_id(organization) or accounts.create_organization(organization, organization)
        if accounts.find_project(org_id, project) is None:
            accounts.create_project(org_id, project, project)
        user = accounts.create_user(org_id, email, password, org_role="org_admin")
        db.dispose()
        _echo(f"created org admin {user.email} in {organization}")
        return EXIT_OK

    _guard(go)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8080),
) -> None:
    """Run the REST API (requires the 'server' extra)."""
    try:
        import uvicorn
    except ImportError:
        _fail(EXIT_CONFIG, 'install the server extra: pip install "wisen-modelmigration[server]"')
    uvicorn.run("wisen_modelmigration.api.app:create_app", factory=True, host=host, port=port, proxy_headers=False)


@app.command()
def worker() -> None:
    """Run a Redis-backed background worker (requires WMM_REDIS_URL and the 'server' extra)."""

    def go() -> int:
        from .workers.queue import run_worker

        run_worker()
        return EXIT_OK

    _guard(go)


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:
        _echo("interrupted", err=True)
        sys.exit(EXIT_INCOMPLETE)


if __name__ == "__main__":
    main()
