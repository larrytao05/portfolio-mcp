from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261207_0020"
down_revision: str = "20261207_0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "bot_tokens",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("revoked_at", sa.String(32)),
        sa.CheckConstraint(
            "role IN ('macro', 'research', 'post_trade_review')",
            name="ck_bot_tokens_role",
        ),
    )
    op.create_index(
        "ix_bot_tokens_active_name",
        "bot_tokens",
        ["name"],
        unique=True,
        sqlite_where=sa.text("revoked_at IS NULL"),
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "bot_token_calls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("token_id", sa.String(32)),
        sa.Column("token_name", sa.String(64)),
        sa.Column("role", sa.String(32)),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("path", sa.String(512), nullable=False),
        sa.Column("route", sa.String(256)),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.String(32), nullable=False),
    )
    op.create_index("ix_bot_token_calls_token_id", "bot_token_calls", ["token_id"])


def downgrade() -> None:
    op.drop_index("ix_bot_token_calls_token_id", table_name="bot_token_calls")
    op.drop_table("bot_token_calls")
    op.drop_index("ix_bot_tokens_active_name", table_name="bot_tokens")
    op.drop_table("bot_tokens")
