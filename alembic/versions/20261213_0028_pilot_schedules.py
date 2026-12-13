from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261213_0028"
down_revision: str = "20261211_0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pilot_schedules",
        sa.Column("strategy_id", sa.String(64), primary_key=True),
        sa.Column("strategy_revision", sa.Integer, nullable=False),
        sa.Column("mandate_id", sa.String(36), nullable=False),
        sa.Column("trading_date", sa.Date(), nullable=False),
        sa.Column("approved_at", sa.String(32), nullable=False),
        sa.Column("attempted_at", sa.String(32)),
        sa.Column("draft_id", sa.String(36)),
    )
    op.add_column(
        "trading_settings",
        sa.Column("pilot_only", sa.Boolean, nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    with op.batch_alter_table("trading_settings") as batch_op:
        batch_op.drop_column("pilot_only")
    op.drop_table("pilot_schedules")
