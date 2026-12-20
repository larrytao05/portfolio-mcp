import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import create_engine, text

from alembic import command
from portfolio_mcp.api import create_app as _create_app
from portfolio_mcp.database import Database
from portfolio_mcp.schema import UserRecord
from portfolio_mcp.server import create_server as _create_server
from portfolio_mcp.tenancy import FIXTURE_ISSUER, ScopedDatabase
from portfolio_mcp.users import UserStore

Clock = Callable[[], datetime] | None


def owner_database(url: str, clock: Clock = None) -> ScopedDatabase:
    database = Database(url, clock)
    return database.for_user(UserStore(database).provision_fixture_user())


def user_database(url: str, subject: str, clock: Clock = None) -> ScopedDatabase:
    """A second, non-owner user, bound the way an invited sign-in would be."""
    database = Database(url, clock)
    with database.sessions.begin() as session:
        user_id = str(uuid.uuid4())
        session.add(
            UserRecord(
                id=user_id,
                issuer=FIXTURE_ISSUER,
                subject=subject,
                enabled=True,
                is_legacy_owner=False,
                created_at=datetime.now(UTC),
                verified_at=datetime.now(UTC),
            )
        )
    return database.for_user(user_id)


def create_app(*args: Any, **kwargs: Any) -> FastAPI:
    """The app as the bound local owner, without spending the test's clock."""
    if "fixture_identity" not in kwargs:
        url = kwargs.get("database_url")
        if url is None:
            kwargs["fixture_identity"] = True
        else:
            owner_database(url)
    return _create_app(*args, **kwargs)


def bind_backfill_owner(config: Config, monkeypatch: pytest.MonkeyPatch) -> str:
    """Bind a signed-in owner and authorize the ownership backfill to them."""
    command.upgrade(config, "20261214_0029")
    engine = create_engine(config.get_main_option("sqlalchemy.url") or "")
    owner_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, issuer, subject, enabled, is_legacy_owner, "
                "created_at, verified_at) VALUES (:id, :issuer, 'fixture-owner', "
                "true, true, :now, :now)"
            ),
            {"id": owner_id, "issuer": FIXTURE_ISSUER, "now": now},
        )
    engine.dispose()
    monkeypatch.setenv("PORTFOLIO_OWNER_ISSUER", FIXTURE_ISSUER)
    monkeypatch.setenv("PORTFOLIO_OWNER_GOOGLE_SUBJECT", "fixture-owner")
    monkeypatch.setenv("PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID", owner_id)
    return owner_id


def create_server(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
    if kwargs.get("database") is None:
        kwargs["database"] = owner_database(
            kwargs.get("database_url", "sqlite:///portfolio.db"), kwargs.get("clock")
        )
    return _create_server(*args, **kwargs)
