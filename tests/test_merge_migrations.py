import os

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from alembic import command
from tests.tenant_support import bind_backfill_owner


def test_both_prior_migration_heads_upgrade_without_losing_cancellation(
    tmp_path, monkeypatch
):
    for revision in (None, "20260930_0016", "20261110_0011"):
        url = f"sqlite:///{tmp_path / (revision or 'fresh')}.sqlite"
        config = Config("alembic.ini")
        config.set_main_option("sqlalchemy.url", url)
        if revision:
            command.upgrade(config, revision)
        engine = create_engine(url)
        if revision == "20261110_0011":
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO cancellation_attempts VALUES "
                        "('account','order','UNKNOWN',"
                        "'2026-01-01T00:00:00+00:00',"
                        "'2026-01-01T00:00:00+00:00')"
                    )
                )
        bind_backfill_owner(config, monkeypatch)
        command.upgrade(config, "head")
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar()
                == "20261226_0035"
            )
            assert (
                connection.execute(
                    text("SELECT count(*) FROM imported_cancellation_events")
                ).scalar()
                == 0
            )
            expected = 1 if revision == "20261110_0011" else 0
            assert (
                connection.execute(
                    text("SELECT count(*) FROM cancellation_attempts")
                ).scalar()
                == expected
            )
            if expected:
                assert (
                    connection.execute(
                        text("SELECT state FROM cancellation_attempts")
                    ).scalar()
                    == "UNKNOWN"
                )
        engine.dispose()


def test_populated_desk_binds_its_owner_at_0029_then_migrates(tmp_path, monkeypatch):
    from portfolio_mcp import database, users

    url = database.resolve_database_url(f"sqlite:///{tmp_path / 'desk.sqlite'}")
    postgres = bool(os.environ.get("PORTFOLIO_TEST_POSTGRES_URL"))
    monkeypatch.setenv("PORTFOLIO_DATABASE_URL", url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "20261213_0028")
    engine = create_engine(url, poolclass=NullPool)
    assert engine.dialect.name == ("postgresql" if postgres else "sqlite")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, provider, label, account_type, currency, "
                "refreshed_at, is_stale) VALUES ('acct', 'fixture', 'Desk', "
                "'Brokerage', 'USD', '2026-01-01T00:00:00+00:00', false)"
            )
        )
    with pytest.raises(Exception, match="bind-owner"):
        command.upgrade(config, "head")

    assert database.main(["upgrade", "--to", "20261214_0029"]) == 0
    assert (
        users.main(
            ["bind-owner", "--issuer", "https://clerk.example", "--subject", "user_1"]
        )
        == 0
    )
    with engine.connect() as connection:
        owner_id, verified_at = connection.execute(
            text("SELECT id, verified_at FROM users")
        ).one()
    assert verified_at is None
    monkeypatch.setenv("PORTFOLIO_OWNER_ISSUER", " https://clerk.example/ ")
    monkeypatch.setenv("PORTFOLIO_OWNER_GOOGLE_SUBJECT", " user_1 ")
    monkeypatch.setenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", f" {owner_id} ")
    with pytest.raises(Exception, match="sign in once"):
        command.upgrade(config, "head")

    store = users.UserStore(
        database.Database(url, auto_upgrade=False, require_head=False)
    )
    store.mark_verified(owner_id)
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT user_id FROM accounts")).scalar() == (
            owner_id
        )
    engine.dispose()
