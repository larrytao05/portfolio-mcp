from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.bootstrap import create_database_url
from portfolio_mcp.database import Database, resolve_database_url
from portfolio_mcp.provider import ProviderConfigurationError
from tests.conftest import POSTGRES_URL
from tests.tenant_support import owner_database

postgres_only = pytest.mark.skipif(
    not POSTGRES_URL, reason="needs PORTFOLIO_TEST_POSTGRES_URL"
)

_INSERT_EVENT = text(
    "INSERT INTO order_events (event_id, draft_id, event_type, actor, "
    "details_schema_version, details_json, deduplication_key, occurred_at, "
    "user_id) VALUES (:event_id, :draft_id, 'draft_created', 'system', 1, '{}', "
    ":event_id, '2026-09-12T20:00:00.000000Z', :user_id)"
)


@pytest.mark.parametrize(
    "url",
    ["postgres://u:p%40ss@host:5432/db", "postgresql://u:p%40ss@host:5432/db"],
)
def test_hosted_postgres_urls_use_the_bundled_driver(url) -> None:
    assert resolve_database_url(url) == "postgresql+psycopg://u:p%40ss@host:5432/db"


def test_sqlite_urls_are_unchanged() -> None:
    assert resolve_database_url("sqlite:///portfolio.db") == "sqlite:///portfolio.db"


def test_database_url_prefers_explicit_then_unpooled_hosted_postgres() -> None:
    assert create_database_url({}) == "sqlite:///portfolio.db"
    assert create_database_url({"DATABASE_URL_UNPOOLED": "postgres://h/db"}) == (
        "postgres://h/db"
    )
    assert (
        create_database_url(
            {
                "PORTFOLIO_DATABASE_URL": "postgresql://explicit/db",
                "DATABASE_URL_UNPOOLED": "postgres://h/db",
            }
        )
        == "postgresql://explicit/db"
    )


def test_hosted_app_never_falls_back_to_a_local_sqlite_file() -> None:
    with pytest.raises(ProviderConfigurationError, match="PORTFOLIO_DATABASE_URL"):
        create_database_url({"VERCEL": "1", "DATABASE_URL": "postgres://pooled/db"})


@postgres_only
def test_postgres_order_events_are_append_only_and_reference_checked(tmp_path) -> None:
    database = owner_database(f"sqlite:///{tmp_path / 'events.db'}")
    owner = database.user_id
    assert database.engine.dialect.name == "postgresql"
    event_id = str(uuid4())
    with database.sessions.begin() as session:
        session.execute(
            _INSERT_EVENT, {"event_id": event_id, "draft_id": None, "user_id": owner}
        )

    for statement in (
        "UPDATE order_events SET code = 'changed'",
        "DELETE FROM order_events",
    ):
        with pytest.raises(IntegrityError, match="append-only"):
            with database.sessions.begin() as session:
                session.execute(text(statement))
    with pytest.raises(IntegrityError, match="invalid order event draft reference"):
        with database.sessions.begin() as session:
            session.execute(
                _INSERT_EVENT,
                {"event_id": str(uuid4()), "draft_id": str(uuid4()), "user_id": owner},
            )
    with database.sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM order_events")) == 1


@postgres_only
def test_postgres_submission_lock_excludes_other_connections(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'locks.db'}"
    first, second = Database(url), Database(url)
    # Separate scopes stand in for separate server instances.
    second.submission_locks._scope = "other-instance"  # type: ignore[attr-defined]
    with first.submission_locks.claim("draft") as claimed:
        assert claimed
        with second.submission_locks.claim("draft") as contended:
            assert not contended
        with second.submission_locks.claim("other-draft") as unrelated:
            assert unrelated
    with second.submission_locks.claim("draft") as released:
        assert released


@postgres_only
def test_postgres_migrations_are_idempotent_across_restarts(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'restart.db'}"
    Database(url)
    reopened = Database(url)
    with reopened.sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM alembic_version")) == 1
