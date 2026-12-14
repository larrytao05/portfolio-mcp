import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI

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


def create_app(*args: Any, fixture_identity: bool = True, **kwargs: Any) -> FastAPI:
    return _create_app(*args, fixture_identity=fixture_identity, **kwargs)


def create_server(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
    if kwargs.get("database") is None:
        kwargs["database"] = owner_database(
            kwargs.get("database_url", "sqlite:///portfolio.db"), kwargs.get("clock")
        )
    return _create_server(*args, **kwargs)
