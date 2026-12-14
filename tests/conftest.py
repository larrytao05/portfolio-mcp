import hashlib
import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.pool import NullPool

from portfolio_mcp import database

POSTGRES_URL = os.environ.get("PORTFOLIO_TEST_POSTGRES_URL")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "sqlite_only: inspects the SQLite file directly")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if not POSTGRES_URL:
        return
    skip = pytest.mark.skip(reason="SQLite-specific; skipped on Postgres")
    for item in items:
        if item.get_closest_marker("sqlite_only"):
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def postgres_databases(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Maps each test's SQLite file URL to its own schema on the test Postgres."""
    if not POSTGRES_URL:
        yield
        return
    monkeypatch.setenv("PORTFOLIO_ALLOW_AUTO_MIGRATE", "1")
    base = make_url(database.resolve_database_url(POSTGRES_URL))
    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    schemas: set[str] = set()

    def resolve(database_url: str) -> str:
        url = make_url(database_url)
        if url.get_backend_name() != "sqlite":
            return database_url
        digest = hashlib.sha256(str(url.database).encode()).hexdigest()[:24]
        schema = f"t_{digest}"
        if schema not in schemas:
            with admin.connect() as connection:
                connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
            schemas.add(schema)
        return base.update_query_dict(
            {"options": f"-csearch_path={schema}"}
        ).render_as_string(hide_password=False)

    def unpooled_engine(database_url: str) -> Engine:
        return create_engine(database_url, poolclass=NullPool)

    monkeypatch.setattr(database, "resolve_database_url", resolve)
    monkeypatch.setattr(database, "_create_engine", unpooled_engine)
    try:
        yield
    finally:
        with admin.connect() as connection:
            for schema in schemas:
                connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        admin.dispose()
