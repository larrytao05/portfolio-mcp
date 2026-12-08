from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261207_0019"
down_revision: str = "20261111_0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "daily_bars",
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("bar_date", sa.Date(), nullable=False),
        sa.Column("open", sa.Text(), nullable=False),
        sa.Column("high", sa.Text(), nullable=False),
        sa.Column("low", sa.Text(), nullable=False),
        sa.Column("close", sa.Text(), nullable=False),
        sa.Column("volume", sa.BigInteger(), nullable=False),
        sa.Column("adjusted_close", sa.Text(), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("symbol", "bar_date"),
    )
    op.create_table(
        "universe_symbols",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("asset_class", sa.String(64), nullable=False),
        sa.Column("avg_dollar_volume", sa.Text()),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.String(32), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("universe_symbols")
    op.drop_table("daily_bars")
