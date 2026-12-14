from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261214_0029"
down_revision: str = "20261213_0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column(
            "is_legacy_owner", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("verified_at", sa.String(32)),
        sa.UniqueConstraint("issuer", "subject", name="uq_users_identity"),
    )
    op.create_index(
        "uq_users_single_legacy_owner",
        "users",
        ["is_legacy_owner"],
        unique=True,
        sqlite_where=sa.text("is_legacy_owner"),
        postgresql_where=sa.text("is_legacy_owner"),
    )


def downgrade() -> None:
    op.drop_index("uq_users_single_legacy_owner", table_name="users")
    op.drop_table("users")
