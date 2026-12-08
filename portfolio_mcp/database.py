from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Engine, create_engine, make_url
from sqlalchemy.orm import sessionmaker

from alembic import command
from portfolio_mcp.submission_locks import SubmissionLocks

_MIGRATION_LOCK_ID = 7_216_340_915


def resolve_database_url(database_url: str) -> str:
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    return url.render_as_string(hide_password=False)


def _create_engine(database_url: str) -> Engine:
    if make_url(database_url).get_backend_name() == "postgresql":
        return create_engine(database_url, pool_pre_ping=True, pool_recycle=300)
    return create_engine(database_url)


def upgrade_database(database_url: str) -> None:
    database_url = resolve_database_url(database_url)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    if make_url(database_url).get_backend_name() != "postgresql":
        command.upgrade(config, "head")
        return
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.execute(
                text("SELECT pg_advisory_lock(:id)"), {"id": _MIGRATION_LOCK_ID}
            )
            connection.commit()
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()


class Database:
    def __init__(
        self,
        database_url: str,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        database_url = resolve_database_url(database_url)
        upgrade_database(database_url)
        self.engine = _create_engine(database_url)
        self.submission_locks = SubmissionLocks.for_engine(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.clock = clock or (lambda: datetime.now(UTC))

    def now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            raise ValueError("Clock must return a timezone-aware timestamp")
        return value.astimezone(UTC)
