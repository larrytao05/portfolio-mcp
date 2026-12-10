from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261210_0025"
down_revision: str = "20261209_0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "desk_alerts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("trading_date", sa.Date(), nullable=False),
        sa.Column("job", sa.String(32), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("sent_at", sa.String(32)),
        sa.Column("channel", sa.String(16)),
        sa.Column("last_error", sa.String(64)),
        sa.UniqueConstraint("trading_date", "job", "key", "code"),
    )


def downgrade() -> None:
    op.drop_table("desk_alerts")
