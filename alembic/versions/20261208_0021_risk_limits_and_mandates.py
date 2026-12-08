from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from portfolio_mcp.migration_guards import (
    create_postgresql_order_event_guards,
    drop_order_event_guards,
    is_postgresql,
)

revision: str = "20261208_0021"
down_revision: str = "20261207_0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTORS = "'dashboard', 'mcp', 'system'"


def upgrade() -> None:
    op.create_table(
        "risk_limits",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("max_position_weight", sa.Text),
        sa.Column("max_daily_loss_pct", sa.Text),
        sa.Column("max_drawdown_pct", sa.Text),
        sa.Column("updated_at", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
    )
    op.create_table(
        "strategy_mandates",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("strategy_id", sa.String(64), nullable=False),
        sa.Column("account_id", sa.String(128), nullable=False),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("allowed_symbols_json", sa.Text, nullable=False),
        sa.Column("max_position_weight", sa.Text, nullable=False),
        sa.Column("max_daily_notional_usd", sa.Text, nullable=False),
        sa.Column("max_daily_orders", sa.Integer, nullable=False),
        sa.Column("max_daily_loss_pct", sa.Text, nullable=False),
        sa.Column("max_drawdown_pct", sa.Text, nullable=False),
        sa.Column("market_hours_only", sa.Boolean, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("updated_at", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.CheckConstraint(
            "environment IN ('paper', 'fixture')",
            name="ck_strategy_mandates_environment",
        ),
    )
    op.create_index(
        "ix_strategy_mandates_strategy_account",
        "strategy_mandates",
        ["strategy_id", "account_id"],
        unique=True,
    )
    op.create_table(
        "mandate_orders",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "draft_id",
            sa.String(36),
            sa.ForeignKey("order_drafts.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "mandate_id",
            sa.String(36),
            sa.ForeignKey("strategy_mandates.id"),
            nullable=False,
        ),
        sa.Column("mandate_version", sa.Integer, nullable=False),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("notional_usd", sa.Text, nullable=False),
        sa.Column("trading_date", sa.Date, nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
    )
    op.create_index(
        "ix_mandate_orders_mandate_date",
        "mandate_orders",
        ["mandate_id", "trading_date"],
    )
    _replace_actor_check(f"{_ACTORS}, 'strategy'")


def downgrade() -> None:
    _replace_actor_check(_ACTORS)
    op.drop_index("ix_mandate_orders_mandate_date", table_name="mandate_orders")
    op.drop_table("mandate_orders")
    op.drop_index(
        "ix_strategy_mandates_strategy_account", table_name="strategy_mandates"
    )
    op.drop_table("strategy_mandates")
    op.drop_table("risk_limits")


def _replace_actor_check(actors: str) -> None:
    drop_order_event_guards()
    with op.batch_alter_table(
        "order_events", recreate="never" if is_postgresql() else "always"
    ) as batch_op:
        batch_op.drop_constraint("ck_order_events_actor", type_="check")
        batch_op.create_check_constraint(
            "ck_order_events_actor", f"actor IN ({actors})"
        )
    _create_order_event_guards()


def _create_order_event_guards() -> None:
    if is_postgresql():
        create_postgresql_order_event_guards()
        return
    op.execute(
        "CREATE TRIGGER order_events_no_update "
        "BEFORE UPDATE ON order_events BEGIN "
        "SELECT RAISE(ABORT, 'order_events are append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER order_events_no_delete "
        "BEFORE DELETE ON order_events BEGIN "
        "SELECT RAISE(ABORT, 'order_events are append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER order_events_validate_refs BEFORE INSERT ON order_events "
        "BEGIN "
        "SELECT RAISE(ABORT, 'invalid order event draft reference') "
        "WHERE NEW.draft_id IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM order_drafts WHERE id = NEW.draft_id); "
        "SELECT RAISE(ABORT, 'invalid order event account reference') "
        "WHERE NEW.draft_id IS NOT NULL AND NEW.account_id IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM order_drafts WHERE id = NEW.draft_id "
        "AND account_id = NEW.account_id); "
        "SELECT RAISE(ABORT, 'invalid order event order reference') "
        "WHERE NEW.order_id IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM orders WHERE id = NEW.order_id "
        "AND (NEW.draft_id IS NULL OR draft_id = NEW.draft_id) "
        "AND (NEW.account_id IS NULL OR account_id = NEW.account_id)); "
        "END"
    )
    op.execute(
        "CREATE TRIGGER order_events_restrict_draft_delete "
        "BEFORE DELETE ON order_drafts WHEN EXISTS ("
        "SELECT 1 FROM order_events WHERE draft_id = OLD.id) BEGIN "
        "SELECT RAISE(ABORT, 'draft has append-only order events'); END"
    )
    op.execute(
        "CREATE TRIGGER order_events_restrict_order_delete "
        "BEFORE DELETE ON orders WHEN EXISTS ("
        "SELECT 1 FROM order_events WHERE order_id = OLD.id) BEGIN "
        "SELECT RAISE(ABORT, 'order has append-only order events'); END"
    )
