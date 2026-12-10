from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261209_0024"
down_revision: str = "20261208_0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "strategy_schedules",
        sa.Column("strategy_id", sa.String(64), primary_key=True),
        sa.Column("strategy", sa.String(64), nullable=False),
        sa.Column("params_json", sa.Text, nullable=False),
        sa.Column("run_at", sa.String(5), nullable=False),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.Column("updated_at", sa.String(32), nullable=False),
    )
    op.create_table(
        "desk_job_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("trading_date", sa.Date(), nullable=False),
        sa.Column("job", sa.String(32), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("scheduled_for", sa.String(32), nullable=False),
        sa.Column("started_at", sa.String(32), nullable=False),
        sa.Column("finished_at", sa.String(32)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("detail_json", sa.Text, nullable=False),
        sa.UniqueConstraint("trading_date", "job", "key"),
    )


def downgrade() -> None:
    op.drop_table("desk_job_runs")
    op.drop_table("strategy_schedules")
