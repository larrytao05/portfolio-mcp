from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261208_0021"
down_revision: str = "20261207_0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_METRICS = ("final_equity", "total_return", "annual_return", "max_drawdown")


def upgrade() -> None:
    op.create_table(
        "backtest_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("strategy", sa.String(64), nullable=False),
        sa.Column("params", sa.Text(), nullable=False),
        sa.Column("trial_number", sa.Integer(), nullable=False),
        sa.Column("holdout", sa.Boolean(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("sessions", sa.Integer(), nullable=False),
        sa.Column("initial_cash", sa.Text(), nullable=False),
        sa.Column("fee_bps", sa.Text(), nullable=False),
        sa.Column("slippage_bps", sa.Text(), nullable=False),
        sa.Column("trade_count", sa.Integer(), nullable=False),
        *(sa.Column(name, sa.Text(), nullable=False) for name in _METRICS),
        sa.Column("sharpe", sa.Text()),
        sa.Column("turnover", sa.Text(), nullable=False),
        sa.Column("benchmark_symbol", sa.String(32), nullable=False),
        *(
            sa.Column(f"benchmark_{name}", sa.Text(), nullable=False)
            for name in _METRICS
        ),
        sa.Column("benchmark_sharpe", sa.Text()),
        sa.Column("benchmark_turnover", sa.Text(), nullable=False),
        sa.Column("data_fingerprint", sa.String(64), nullable=False),
        sa.Column("equity_curve", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.UniqueConstraint("strategy", "trial_number"),
    )


def downgrade() -> None:
    op.drop_table("backtest_runs")
