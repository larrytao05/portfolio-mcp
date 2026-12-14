import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from portfolio_mcp import database
from portfolio_mcp.database import (
    Database,
    SchemaNotReadyError,
    auto_upgrade_allowed,
    upgrade_database,
)


def test_auto_upgrade_is_limited_to_local_sqlite() -> None:
    assert auto_upgrade_allowed("sqlite:///x.db", {})
    assert not auto_upgrade_allowed("sqlite:///x.db", {"VERCEL": "1"})
    assert not auto_upgrade_allowed("postgresql+psycopg://h/db", {})
    assert auto_upgrade_allowed(
        "postgresql+psycopg://h/db", {"PORTFOLIO_ALLOW_AUTO_MIGRATE": "1"}
    )
    assert not auto_upgrade_allowed(
        "postgresql+psycopg://h/db",
        {"PORTFOLIO_ALLOW_AUTO_MIGRATE": "1", "VERCEL": "1"},
    )


@pytest.mark.sqlite_only
def test_schema_check_refuses_missing_or_stale_versions(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    with pytest.raises(SchemaNotReadyError):
        Database(url, auto_upgrade=False)
    upgrade_database(url)
    Database(url, auto_upgrade=False)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'bogus'"))
    engine.dispose()
    with pytest.raises(SchemaNotReadyError):
        Database(url, auto_upgrade=False)


@pytest.mark.sqlite_only
def test_unreachable_databases_raise_instead_of_closing_the_app(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'missing' / 'portfolio.db'}"
    with pytest.raises(OperationalError):
        Database(url, auto_upgrade=False)


@pytest.mark.sqlite_only
def test_upgrade_command_migrates_the_configured_database(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    monkeypatch.setenv("PORTFOLIO_DATABASE_URL", url)
    assert database.main(["upgrade"]) == 0
    assert database.main(["check"]) == 0
