"""The 0030 ownership migration on empty and populated desks, on either database."""

import os
import uuid
from datetime import date
from decimal import Decimal

import pytest
import sqlalchemy as sa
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
SEEDED = (
    "accounts",
    "order_drafts",
    "orders",
    "order_events",
    "order_authorizations",
    "cancellation_requests",
    "cancellation_attempts",
    "imported_cancellation_events",
    "bot_tokens",
    "bot_token_calls",
    "strategy_revisions",
    "strategy_mandates",
    "mandate_orders",
    "pilot_schedules",
    "desk_job_runs",
    "desk_alerts",
)


def _engine(tmp_path) -> Engine:  # type: ignore[no-untyped-def]
    url = database.resolve_database_url(f"sqlite:///{tmp_path / 'desk.sqlite'}")
    engine = create_engine(url, poolclass=NullPool)
    postgres = bool(os.environ.get("PORTFOLIO_TEST_POSTGRES_URL"))
    assert engine.dialect.name == ("postgresql" if postgres else "sqlite")
    return engine


def _migrate(engine: Engine, revision: str, *, down: bool = False) -> None:
    config = Config("alembic.ini")
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        (command.downgrade if down else command.upgrade)(config, revision)


def _synthetic(column: sa.Column) -> object:  # type: ignore[type-arg]
    if column.name.endswith("_at"):
        return STAMP
    if isinstance(column.type, sa.Boolean):
        return False
    if isinstance(column.type, sa.Integer):
        return 1
    if isinstance(column.type, sa.Date):
        return date(2026, 1, 2)
    if isinstance(column.type, sa.Numeric):
        return Decimal("1.50")
    return "1.50"


def _seed(connection, table: str, **values: object) -> None:  # type: ignore[no-untyped-def]
    reflected = sa.Table(table, sa.MetaData(), autoload_with=connection)
    for column in reflected.columns:
        required = not column.nullable and column.server_default is None
        serial = column.name == "id" and isinstance(column.type, sa.Integer)
        if column.name not in values and required and not serial:
            values[column.name] = _synthetic(column)
    connection.execute(reflected.insert().values(**values))


def _seed_desk(connection) -> None:  # type: ignore[no-untyped-def]
    _seed(connection, "accounts", id="acct", label="Desk", currency="USD")
    for draft in ("d-order", "d-pilot"):
        _seed(
            connection,
            "order_drafts",
            id=draft,
            account_id="acct",
            side="buy",
            order_type="limit",
            fingerprint=f"fp-{draft}",
            quantity="10.250000",
        )
    _seed(
        connection,
        "orders",
        id="o-1",
        draft_id="d-order",
        client_order_id="client-1",
        account_id="acct",
        state="SUBMITTED",
        version=3,
        quantity="10.250000",
    )
    for event_id, event_type, draft, order in (
        ("ev-audit", "draft_created", None, None),
        ("ev-draft", "draft_created", "d-order", None),
        ("ev-order", "submission_started", "d-order", "o-1"),
    ):
        _seed(
            connection,
            "order_events",
            event_id=event_id,
            event_type=event_type,
            actor="system",
            draft_id=draft,
            order_id=order,
            account_id="acct" if draft else None,
            details_json='{"amount": "10.50"}',
            deduplication_key=event_id,
        )
    _seed(connection, "order_authorizations", id="oa-1", draft_id="d-order")
    _seed(connection, "cancellation_requests", id="cr-1", order_id="o-1")
    _seed(
        connection,
        "cancellation_attempts",
        account_id="acct",
        broker_order_id="b-1",
        state="PENDING",
    )
    _seed(
        connection,
        "imported_cancellation_events",
        account_id="acct",
        broker_order_id="b-1",
        kind="requested",
        state="PENDING",
    )
    _seed(connection, "bot_tokens", id="t-1", role="macro", token_hash="hash-1")
    _seed(connection, "bot_token_calls", token_id="t-1", outcome="allowed")
    _seed(connection, "bot_token_calls", token_id=None, outcome="unknown_token")
    for revision in (1, 2):
        _seed(
            connection, "strategy_revisions", strategy_id="momentum", revision=revision
        )
    _seed(
        connection,
        "strategy_mandates",
        id="m-1",
        strategy_id="momentum",
        account_id="acct",
        environment="paper",
    )
    _seed(connection, "mandate_orders", id="mo-1", draft_id="d-pilot", mandate_id="m-1")
    # Spent pilots: one placed its draft, one was attempted without one.
    for strategy, draft in (("momentum", "d-pilot"), ("meanrev", None)):
        _seed(
            connection,
            "pilot_schedules",
            strategy_id=strategy,
            mandate_id="m-1",
            attempted_at=STAMP,
            draft_id=draft,
        )
    # A job claimed but never finished.
    _seed(
        connection,
        "desk_job_runs",
        job="close",
        key="momentum",
        status="running",
        finished_at=None,
    )
    _seed(connection, "desk_alerts", job="close", key="momentum", code="late")


def _populated(tmp_path) -> Engine:  # type: ignore[no-untyped-def]
    engine = _engine(tmp_path)
    _migrate(engine, BEFORE)
    with engine.begin() as connection:
        _seed_desk(connection)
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
    monkeypatch.setenv("PORTFOLIO_OWNER_ISSUER", f" {ISSUER}/ ")
    monkeypatch.setenv("PORTFOLIO_OWNER_GOOGLE_SUBJECT", owner)
    monkeypatch.setenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", f" {owner} ")


def _revision(engine: Engine) -> str:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()


def _history(engine: Engine) -> dict[str, list[str]]:
    """Every seeded row, without its owner, in a stable order."""
    with engine.connect() as connection:
        return {
            table: sorted(
                repr(sorted((k, v) for k, v in row.items() if k != "user_id"))
                for row in connection.execute(text(f"SELECT * FROM {table}"))
                .mappings()
                .all()
            )
            for table in SEEDED
        }


def _owners(engine: Engine, table: str) -> set[object]:
    with engine.connect() as connection:
        return set(connection.execute(text(f"SELECT user_id FROM {table}")).scalars())


def _call_owners(engine: Engine) -> dict[object, object]:
    with engine.connect() as connection:
        query = text("SELECT token_id, user_id FROM bot_token_calls")
        return {token: user for token, user in connection.execute(query)}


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
        "PORTFOLIO_OWNER_ISSUER",
        "PORTFOLIO_OWNER_GOOGLE_SUBJECT",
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
    monkeypatch.delenv("PORTFOLIO_OWNER_ISSUER")
    monkeypatch.delenv("PORTFOLIO_OWNER_GOOGLE_SUBJECT")
    monkeypatch.setenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", owner)
    _refused(engine, "configured owner identity", history)
    _authorize(monkeypatch, owner)
    monkeypatch.setenv("PORTFOLIO_OWNER_GOOGLE_SUBJECT", "someone-else")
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
    for table in SEEDED:
        if table != "bot_token_calls":
            assert _owners(engine, table) == {owner}, table
    # Calls by a known token follow it; unattributable calls stay unowned.
    assert _call_owners(engine) == {"t-1": owner, None: None}
    with engine.connect() as connection:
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
    history = _history(engine)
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
    assert _history(engine) == history
    _assert_guards_armed(engine)
    _migrate(engine, "head")
    assert _revision(engine) != USERS
    engine.dispose()
