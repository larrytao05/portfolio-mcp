from typing import Any

from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from portfolio_mcp.schema import Base


def upsert_insert(session: Session, model: type[Base]) -> Any:
    if session.get_bind().dialect.name != "postgresql":
        return sqlite_insert(model)
    # psycopg reports rowcount -1 for inserts unless asked to preserve it.
    return postgresql_insert(model).execution_options(preserve_rowcount=True)


def begin_read_snapshot(session: Session) -> None:
    if session.get_bind().dialect.name == "postgresql":
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        return
    session.connection().exec_driver_sql("BEGIN")
