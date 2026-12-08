from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261208_0021"
down_revision: str = "20261207_0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "research_theses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("memo_role", sa.String(32), nullable=False),
        sa.Column("token_id", sa.String(32), nullable=False),
        sa.Column("token_name", sa.String(64), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("symbol", sa.String(16)),
        sa.Column("regime", sa.String(16)),
        sa.Column("score", sa.Text()),
        sa.Column("earnings_flag", sa.Boolean()),
        sa.Column("confidence", sa.Text()),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("catalysts_json", sa.Text()),
        sa.Column("invalidation_rule", sa.Text()),
        sa.Column("sources_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.CheckConstraint(
            "(memo_role = 'macro' AND regime IS NOT NULL"
            " AND regime IN ('risk_on', 'neutral', 'defensive')"
            " AND symbol IS NULL AND score IS NULL AND earnings_flag IS NULL)"
            " OR (memo_role = 'research' AND regime IS NULL AND symbol IS NOT NULL"
            " AND score IS NOT NULL AND earnings_flag IS NOT NULL)"
            " OR (memo_role = 'post_trade_review' AND regime IS NULL"
            " AND symbol IS NULL AND score IS NULL AND earnings_flag IS NULL)",
            name="ck_research_theses_shape",
        ),
        sa.CheckConstraint(
            "score IS NULL OR CAST(score AS REAL) BETWEEN -1 AND 1",
            name="ck_research_theses_score",
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR CAST(confidence AS REAL) BETWEEN 0 AND 1",
            name="ck_research_theses_confidence",
        ),
    )
    op.create_index("ix_research_theses_role", "research_theses", ["memo_role", "id"])
    op.create_index("ix_research_theses_symbol", "research_theses", ["symbol", "id"])


def downgrade() -> None:
    op.drop_index("ix_research_theses_symbol", table_name="research_theses")
    op.drop_index("ix_research_theses_role", table_name="research_theses")
    op.drop_table("research_theses")
