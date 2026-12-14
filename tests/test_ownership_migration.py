"""The 0030 ownership migration on a populated desk, run straight on SQLite."""

import uuid

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DatabaseError

from alembic import command

USERS = "20261214_0029"
STAMP = "2026-01-01T00:00:00+00:00"


def _populated(tmp_path):  # type: ignore[no-untyped-def]
    url = f"sqlite:///{tmp_path / 'desk.sqlite'}"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "20261213_0028")
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, provider, label, account_type, currency, "
                "refreshed_at, is_stale) VALUES ('acct', 'fixture', 'Desk', "
                "'Brokerage', 'USD', :at, 0)"
            ),
            {"at": STAMP},
        )
        connection.execute(
            text(
                "INSERT INTO cancellation_attempts (account_id, broker_order_id, "
                "state, created_at, updated_at) VALUES ('acct', 'b-1', 'PENDING', "
                ":at, :at)"
            ),
            {"at": STAMP},
        )
    command.upgrade(config, USERS)
    return config, engine


def _add_user(engine, *, owner: bool, enabled: bool = True) -> str:  # type: ignore[no-untyped-def]
    user_id = str(uuid.uuid4())
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, issuer, subject, enabled, is_legacy_owner, "
                "created_at, verified_at) VALUES (:id, 'https://clerk.example', "
                ":id, :enabled, :owner, :at, :at)"
            ),
            {"id": user_id, "enabled": enabled, "owner": owner, "at": STAMP},
        )
    return user_id


def _revision(engine) -> str:  # type: ignore[no-untyped-def]
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()


def test_preflight_refuses_without_one_enabled_authorized_owner(
    tmp_path, monkeypatch
) -> None:
    config, engine = _populated(tmp_path)
    with pytest.raises(Exception, match="exactly one bound owner"):
        command.upgrade(config, "head")

    disabled = _add_user(engine, owner=True, enabled=False)
    with pytest.raises(Exception, match="must be enabled"):
        command.upgrade(config, "head")
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": disabled})

    owner = _add_user(engine, owner=True)
    monkeypatch.setenv("PORTFOLIO_OWNER_CLERK_SUBJECT", "someone-else")
    with pytest.raises(Exception, match="configured owner identity"):
        command.upgrade(config, "head")
    monkeypatch.setenv("PORTFOLIO_OWNER_CLERK_SUBJECT", owner)
    with pytest.raises(Exception, match="PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID"):
        command.upgrade(config, "head")
    assert _revision(engine) == USERS
    engine.dispose()


def test_backfill_owns_existing_rows_and_guards_cross_owner_writes(
    tmp_path, monkeypatch
) -> None:
    config, engine = _populated(tmp_path)
    owner = _add_user(engine, owner=True)
    other = _add_user(engine, owner=False)
    monkeypatch.setenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", owner)
    command.upgrade(config, "head")
    command.upgrade(config, "head")

    with engine.connect() as connection:
        assert connection.execute(text("SELECT user_id FROM accounts")).all() == [
            (owner,)
        ]
        assert connection.execute(
            text("SELECT user_id, state FROM cancellation_attempts")
        ).all() == [(owner, "PENDING")]
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []

    insert_import = text(
        "INSERT INTO imported_cancellation_events (account_id, broker_order_id, "
        "kind, state, occurred_at, user_id) VALUES ('acct', 'b-1', 'requested', "
        "'PENDING', :at, :user)"
    )
    with pytest.raises(DatabaseError, match="invalid cancellation attempt reference"):
        with engine.begin() as connection:
            connection.execute(insert_import, {"at": STAMP, "user": other})
    with engine.begin() as connection:
        connection.execute(insert_import, {"at": STAMP, "user": owner})
    with pytest.raises(DatabaseError, match="append-only"):
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM imported_cancellation_events"))
    engine.dispose()


def test_downgrade_refuses_to_merge_another_users_data(tmp_path, monkeypatch) -> None:
    config, engine = _populated(tmp_path)
    owner = _add_user(engine, owner=True)
    other = _add_user(engine, owner=False)
    monkeypatch.setenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", owner)
    command.upgrade(config, "head")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, provider, label, account_type, currency, "
                "refreshed_at, is_stale, user_id) VALUES ('acct-b', 'fixture', "
                "'Other', 'Brokerage', 'USD', :at, 0, :user)"
            ),
            {"at": STAMP, "user": other},
        )
    with pytest.raises(Exception, match="other users' desk data"):
        command.downgrade(config, USERS)

    with engine.begin() as connection:
        connection.execute(text("DELETE FROM accounts WHERE id = 'acct-b'"))
    command.downgrade(config, USERS)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT id FROM accounts")).all() == [("acct",)]
    command.upgrade(config, "head")
    assert _revision(engine) != USERS
    engine.dispose()
