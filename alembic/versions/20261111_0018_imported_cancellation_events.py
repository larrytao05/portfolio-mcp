from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from portfolio_mcp.migration_guards import (
    create_postgresql_guard,
    drop_guard,
    is_postgresql,
)

revision: str = "20261111_0018"
down_revision: str = "20261111_0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_EVENTS_EXIST = (
    "EXISTS (SELECT 1 FROM imported_cancellation_events "
    "WHERE account_id = OLD.account_id AND broker_order_id = OLD.broker_order_id)"
)
_GUARDS = (
    ("imported_cancellation_events_no_update", "imported_cancellation_events"),
    ("imported_cancellation_events_no_delete", "imported_cancellation_events"),
    ("imported_cancellation_events_validate_refs", "imported_cancellation_events"),
    ("cancellation_attempts_restrict_identity_change", "cancellation_attempts"),
    ("cancellation_attempts_restrict_delete", "cancellation_attempts"),
)


def _create_postgresql_guards() -> None:
    append_only = [("imported cancellation events are append-only", None)]
    create_postgresql_guard(
        "imported_cancellation_events_no_update",
        "imported_cancellation_events",
        "BEFORE UPDATE",
        append_only,
    )
    create_postgresql_guard(
        "imported_cancellation_events_no_delete",
        "imported_cancellation_events",
        "BEFORE DELETE",
        append_only,
    )
    create_postgresql_guard(
        "imported_cancellation_events_validate_refs",
        "imported_cancellation_events",
        "BEFORE INSERT",
        [
            (
                "invalid cancellation attempt reference",
                "NOT EXISTS (SELECT 1 FROM cancellation_attempts "
                "WHERE account_id = NEW.account_id "
                "AND broker_order_id = NEW.broker_order_id)",
            )
        ],
    )
    create_postgresql_guard(
        "cancellation_attempts_restrict_identity_change",
        "cancellation_attempts",
        "BEFORE UPDATE OF account_id, broker_order_id",
        [("cancellation attempt has append-only events", _EVENTS_EXIST)],
    )
    create_postgresql_guard(
        "cancellation_attempts_restrict_delete",
        "cancellation_attempts",
        "BEFORE DELETE",
        [("cancellation attempt has append-only events", _EVENTS_EXIST)],
    )


def upgrade() -> None:
    op.create_table(
        "imported_cancellation_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.String(128), nullable=False),
        sa.Column("broker_order_id", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("occurred_at", sa.String(32), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id", "broker_order_id"],
            [
                "cancellation_attempts.account_id",
                "cancellation_attempts.broker_order_id",
            ],
        ),
    )

    if is_postgresql():
        _create_postgresql_guards()
        return
    op.execute(
        "CREATE TRIGGER imported_cancellation_events_no_update "
        "BEFORE UPDATE ON imported_cancellation_events BEGIN "
        "SELECT RAISE(ABORT, 'imported cancellation events are append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER imported_cancellation_events_no_delete "
        "BEFORE DELETE ON imported_cancellation_events BEGIN "
        "SELECT RAISE(ABORT, 'imported cancellation events are append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER imported_cancellation_events_validate_refs "
        "BEFORE INSERT ON imported_cancellation_events WHEN NOT EXISTS ("
        "SELECT 1 FROM cancellation_attempts WHERE account_id = NEW.account_id "
        "AND broker_order_id = NEW.broker_order_id) BEGIN "
        "SELECT RAISE(ABORT, 'invalid cancellation attempt reference'); END"
    )
    op.execute(
        "CREATE TRIGGER cancellation_attempts_restrict_identity_change "
        "BEFORE UPDATE OF account_id, broker_order_id ON cancellation_attempts "
        "WHEN EXISTS (SELECT 1 FROM imported_cancellation_events "
        "WHERE account_id = OLD.account_id AND broker_order_id = OLD.broker_order_id) "
        "BEGIN SELECT RAISE(ABORT, 'cancellation attempt has append-only events'); END"
    )
    op.execute(
        "CREATE TRIGGER cancellation_attempts_restrict_delete "
        "BEFORE DELETE ON cancellation_attempts WHEN EXISTS ("
        "SELECT 1 FROM imported_cancellation_events WHERE account_id = OLD.account_id "
        "AND broker_order_id = OLD.broker_order_id) BEGIN "
        "SELECT RAISE(ABORT, 'cancellation attempt has append-only events'); END"
    )


def downgrade() -> None:
    for name, table in reversed(_GUARDS):
        drop_guard(name, table)
    op.drop_table("imported_cancellation_events")
