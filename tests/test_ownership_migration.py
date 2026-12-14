"""The 0030 ownership migration on empty and populated desks, on either database."""

import uuid

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DatabaseError
from sqlalchemy.pool import NullPool

from alembic import command
from portfolio_mcp import database

BEFORE = "20261213_0028"
USERS = "20261214_0029"
STAMP = "2026-01-01T00:00:00.000000Z"
ISSUER = "https://clerk.example"
HISTORY = (
    "SELECT event_id, draft_id, event_type, actor, details_json, "
    "deduplication_key, occurred_at FROM order_events ORDER BY event_id",
    "SELECT account_id, broker_order_id, kind, state, occurred_at "
    "FROM imported_cancellation_events ORDER BY id",
    "SELECT account_id, broker_order_id, state FROM cancellation_attempts",
    "SELECT id, label, is_stale FROM accounts ORDER BY id",
)


def _engine(tmp_path) -> Engine:  # type: ignore[no-untyped-def]
    url = database.resolve_database_url(f"sqlite:///{tmp_path / 'desk.sqlite'}")
    return create_engine(url, poolclass=NullPool)


def _migrate(engine: Engine, revision: str, *, down: bool = False) -> None:
    config = Config("alembic.ini")
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        (command.downgrade if down else command.upgrade)(config, revision)


def _populated(tmp_path) -> Engine:  # type: ignore[no-untyped-def]
    engine = _engine(tmp_path)
    _migrate(engine, BEFORE)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, provider, label, account_type, currency, "
                "refreshed_at, is_stale) VALUES ('acct', 'fixture', 'Desk', "
                "'Brokerage', 'USD', :at, :stale)"
            ),
            {"at": STAMP, "stale": False},
        )
        connection.execute(
            text(
                "INSERT INTO cancellation_attempts (account_id, broker_order_id, "
                "state, created_at, updated_at) VALUES ('acct', 'b-1', 'PENDING', "
                ":at, :at)"
            ),
            {"at": STAMP},
        )
        connection.execute(
            text(
                "INSERT INTO imported_cancellation_events (account_id, "
                "broker_order_id, kind, state, occurred_at) VALUES ('acct', 'b-1', "
                "'requested', 'PENDING', :at)"
            ),
            {"at": STAMP},
        )
        connection.execute(
            text(
                "INSERT INTO order_events (event_id, event_type, actor, "
                "details_schema_version, details_json, deduplication_key, "
                "occurred_at) VALUES ('ev-1', 'draft_created', 'system', 1, "
                "'{\"amount\": \"10.50\"}', 'ev-1', :at)"
            ),
            {"at": STAMP},
        )
    _migrate(engine, USERS)
    return engine


def _add_user(
    engine: Engine, *, owner: bool, enabled: bool = True, verified: bool = True
) -> str:
    user_id = str(uuid.uuid4())
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, issuer, subject, enabled, is_legacy_owner, "
                "created_at, verified_at) VALUES (:id, :issuer, :id, :enabled, "
                ":owner, :at, :verified)"
            ),
            {
                "id": user_id,
                "issuer": ISSUER,
                "enabled": enabled,
                "owner": owner,
                "at": STAMP,
                "verified": STAMP if verified else None,
            },
        )
    return user_id


def _delete_user(engine: Engine, user_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})


def _authorize(monkeypatch, owner: str) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("CLERK_ISSUER", f" {ISSUER}/ ")
    monkeypatch.setenv("PORTFOLIO_OWNER_CLERK_SUBJECT", owner)
    monkeypatch.setenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", f" {owner} ")


def _revision(engine: Engine) -> str:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()


def _history(engine: Engine) -> list[list[tuple[object, ...]]]:
    with engine.connect() as connection:
        return [
            [tuple(row) for row in connection.execute(text(query))] for query in HISTORY
        ]


def _assert_guards_armed(engine: Engine) -> None:
    for statement in (
        "UPDATE order_events SET actor = 'dashboard'",
        "DELETE FROM order_events",
        "UPDATE imported_cancellation_events SET state = 'CANCELED'",
        "DELETE FROM imported_cancellation_events",
    ):
        with pytest.raises(DatabaseError, match="append-only"):
            with engine.begin() as connection:
                connection.execute(text(statement))
    with pytest.raises(DatabaseError, match="append-only events"):
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM cancellation_attempts"))


def _refused(engine: Engine, match: str, history: object) -> None:
    with pytest.raises(Exception, match=match):
        _migrate(engine, "head")
    assert _revision(engine) == USERS
    assert _history(engine) == history
    _assert_guards_armed(engine)


def test_empty_install_reaches_head_without_an_owner(tmp_path, monkeypatch) -> None:
    for name in (
        "CLERK_ISSUER",
        "PORTFOLIO_OWNER_CLERK_SUBJECT",
        "PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    engine = _engine(tmp_path)
    _migrate(engine, "head")
    _migrate(engine, "head")
    assert _revision(engine) not in (BEFORE, USERS)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM users")).scalar() == 0
    engine.dispose()


def test_refusals_leave_history_and_guards_intact(tmp_path, monkeypatch) -> None:
    engine = _populated(tmp_path)
    history = _history(engine)
    _refused(engine, "exactly one bound owner", history)

    disabled = _add_user(engine, owner=True, enabled=False)
    _authorize(monkeypatch, disabled)
    _refused(engine, "must be enabled", history)
    _delete_user(engine, disabled)

    pending = _add_user(engine, owner=True, verified=False)
    _authorize(monkeypatch, pending)
    _refused(engine, "sign in once", history)
    _delete_user(engine, pending)

    owner = _add_user(engine, owner=True)
    monkeypatch.delenv("CLERK_ISSUER")
    monkeypatch.delenv("PORTFOLIO_OWNER_CLERK_SUBJECT")
    monkeypatch.setenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", owner)
    _refused(engine, "configured owner identity", history)
    _authorize(monkeypatch, owner)
    monkeypatch.setenv("PORTFOLIO_OWNER_CLERK_SUBJECT", "someone-else")
    _refused(engine, "configured owner identity", history)
    _authorize(monkeypatch, owner)
    monkeypatch.delenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID")
    _refused(engine, "PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", history)

    _authorize(monkeypatch, owner)
    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text(
                "INSERT INTO schwab_account_mappings (id, account_id, "
                "schwab_account_hash, masked_account_number, created_at, "
                "updated_at) VALUES ('m-1', 'ghost', 'hash', '****1', :at, :at)"
            ),
            {"at": STAMP},
        )
    _refused(engine, "reference missing accounts", history)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM schwab_account_mappings"))

    _migrate(engine, "head")
    assert _revision(engine) not in (BEFORE, USERS)
    engine.dispose()


def test_backfill_preserves_history_and_rearms_owner_guards(
    tmp_path, monkeypatch
) -> None:
    engine = _populated(tmp_path)
    history = _history(engine)
    owner = _add_user(engine, owner=True)
    other = _add_user(engine, owner=False)
    _authorize(monkeypatch, owner)
    _migrate(engine, "head")
    _migrate(engine, "head")

    assert _history(engine) == history
    with engine.connect() as connection:
        for table in (
            "accounts",
            "cancellation_attempts",
            "imported_cancellation_events",
            "order_events",
        ):
            owners = connection.execute(text(f"SELECT user_id FROM {table}")).all()
            assert owners == [(owner,)]
        if engine.dialect.name == "sqlite":
            assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    _assert_guards_armed(engine)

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
    engine.dispose()


def test_downgrade_refuses_to_merge_another_users_data(tmp_path, monkeypatch) -> None:
    engine = _populated(tmp_path)
    owner = _add_user(engine, owner=True)
    other = _add_user(engine, owner=False)
    _authorize(monkeypatch, owner)
    _migrate(engine, "head")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, provider, label, account_type, currency, "
                "refreshed_at, is_stale, user_id) VALUES ('acct-b', 'fixture', "
                "'Other', 'Brokerage', 'USD', :at, :stale, :user)"
            ),
            {"at": STAMP, "stale": False, "user": other},
        )
    with pytest.raises(Exception, match="other users' desk data"):
        _migrate(engine, USERS, down=True)

    with engine.begin() as connection:
        connection.execute(text("DELETE FROM accounts WHERE id = 'acct-b'"))
    _migrate(engine, USERS, down=True)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT id FROM accounts")).all() == [("acct",)]
    _assert_guards_armed(engine)
    _migrate(engine, "head")
    assert _revision(engine) != USERS
    engine.dispose()
