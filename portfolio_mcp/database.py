import argparse
import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Engine, create_engine, make_url
from sqlalchemy.orm import sessionmaker

from alembic import command
from portfolio_mcp.submission_locks import SubmissionLocks

if TYPE_CHECKING:
    from portfolio_mcp.tenancy import ScopedDatabase

_MIGRATION_LOCK_ID = 7_216_340_915


class SchemaNotReadyError(RuntimeError):
    pass


def resolve_database_url(database_url: str) -> str:
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    return url.render_as_string(hide_password=False)


def _create_engine(database_url: str) -> Engine:
    if make_url(database_url).get_backend_name() == "postgresql":
        return create_engine(database_url, pool_pre_ping=True, pool_recycle=300)
    return create_engine(database_url)


def _alembic_config(database_url: str) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def auto_upgrade_allowed(
    database_url: str, environment: Mapping[str, str] | None = None
) -> bool:
    source = os.environ if environment is None else environment
    if source.get("VERCEL"):
        return False
    if make_url(database_url).get_backend_name() == "sqlite":
        return True
    return source.get("PORTFOLIO_ALLOW_AUTO_MIGRATE") == "1"


def check_schema(engine: Engine, database_url: str) -> None:
    script = ScriptDirectory.from_config(_alembic_config(database_url))
    with engine.connect() as connection:
        current = set(MigrationContext.configure(connection).get_current_heads())
    if current != set(script.get_heads()):
        raise SchemaNotReadyError(
            "Database schema is not at the expected version; run "
            "`python -m portfolio_mcp.database upgrade` first"
        )


def upgrade_database(database_url: str, revision: str = "head") -> None:
    database_url = resolve_database_url(database_url)
    config = _alembic_config(database_url)
    if make_url(database_url).get_backend_name() != "postgresql":
        command.upgrade(config, revision)
        return
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.execute(
                text("SELECT pg_advisory_lock(:id)"), {"id": _MIGRATION_LOCK_ID}
            )
            connection.commit()
            config.attributes["connection"] = connection
            command.upgrade(config, revision)
    finally:
        engine.dispose()


def at_revision(database_url: str, revision: str) -> bool:
    database_url = resolve_database_url(database_url)
    engine = _create_engine(database_url)
    try:
        with engine.connect() as connection:
            heads = MigrationContext.configure(connection).get_current_heads()
    finally:
        engine.dispose()
    return set(heads) == {revision}


def reaches_revision(database_url: str, revision: str) -> bool:
    script = ScriptDirectory.from_config(_alembic_config(database_url))
    engine = _create_engine(database_url)
    try:
        with engine.connect() as connection:
            heads = MigrationContext.configure(connection).get_current_heads()
    finally:
        engine.dispose()
    return any(
        step.revision == revision
        for head in heads
        for step in script.iterate_revisions(head, "base")
    )


class Database:
    def __init__(
        self,
        database_url: str,
        clock: Callable[[], datetime] | None = None,
        *,
        auto_upgrade: bool | None = None,
        require_head: bool = True,
    ) -> None:
        database_url = resolve_database_url(database_url)
        if auto_upgrade is None:
            auto_upgrade = auto_upgrade_allowed(database_url)
        if auto_upgrade:
            upgrade_database(database_url)
        self.engine = _create_engine(database_url)
        if not auto_upgrade and require_head:
            try:
                check_schema(self.engine, database_url)
            except Exception:
                self.engine.dispose()
                raise
        self.submission_locks = SubmissionLocks.for_engine(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.unscoped_sessions = sessionmaker(
            self.engine, expire_on_commit=False, info={"tenant_unscoped": True}
        )
        self.clock = clock or (lambda: datetime.now(UTC))

    def for_user(self, user_id: str) -> "ScopedDatabase":
        from portfolio_mcp.schema import UserRecord
        from portfolio_mcp.tenancy import ScopedDatabase, TenantScopeError

        with self.sessions() as session:
            user = session.get(UserRecord, user_id)
            if user is None or not user.enabled:
                raise TenantScopeError("Unknown or disabled user")
            legacy_owner = user.is_legacy_owner
        return ScopedDatabase(self, user_id, is_legacy_owner=legacy_owner)

    def now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            raise ValueError("Clock must return a timezone-aware timestamp")
        return value.astimezone(UTC)


def main(argv: list[str] | None = None) -> int:
    from portfolio_mcp.bootstrap import create_database_url

    parser = argparse.ArgumentParser(prog="python -m portfolio_mcp.database")
    commands = parser.add_subparsers(dest="command", required=True)
    upgrade = commands.add_parser(
        "upgrade", help="Migrate the configured database to head"
    )
    upgrade.add_argument("--to", default="head", help="Target revision")
    commands.add_parser("check", help="Exit 1 unless the schema is at head")
    args = parser.parse_args(argv)
    database_url = resolve_database_url(create_database_url())
    if args.command == "upgrade":
        upgrade_database(database_url, args.to)
        print(f"database schema is at {args.to}")
        return 0
    engine = _create_engine(database_url)
    try:
        check_schema(engine, database_url)
    except SchemaNotReadyError as error:
        parser.exit(1, f"{error}\n")
    finally:
        engine.dispose()
    print("database schema is at head")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
