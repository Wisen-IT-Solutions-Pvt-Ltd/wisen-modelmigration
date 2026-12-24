from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from wisen_modelmigration.evaluation.assertions import _CUSTOM  # noqa: E402

SECRET = "test-secret-key-that-is-long-enough-0123456789"


@pytest.fixture(autouse=True)
def _isolate_custom_assertions() -> Iterator[None]:
    saved = dict(_CUSTOM)
    yield
    _CUSTOM.clear()
    _CUSTOM.update(saved)


@pytest.fixture(autouse=True)
def _no_real_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Tests never see real provider credentials or the user's Anthropic profile."""
    for key in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_PROFILE",
        "ANTHROPIC_FEDERATION_RULE_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))


@pytest.fixture
def sqlite_url(tmp_path: Path) -> str:
    return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture
def postgres_url() -> str:
    url = os.environ.get("WMM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WMM_TEST_POSTGRES_URL not set")
    return url


@pytest.fixture(params=["sqlite", "postgres"])
def any_db_url(request: pytest.FixtureRequest, sqlite_url: str) -> str:
    """A fresh database: SQLite always, PostgreSQL when WMM_TEST_POSTGRES_URL is set."""
    if request.param == "sqlite":
        return sqlite_url
    url = os.environ.get("WMM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WMM_TEST_POSTGRES_URL not set")
    from sqlalchemy import create_engine, text

    engine = create_engine(
        url.replace("postgresql://", "postgresql+psycopg://", 1) if url.startswith("postgresql://") else url
    )
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    engine.dispose()
    return url
