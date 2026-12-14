from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261214_0033"
down_revision: str = "20261214_0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("admitted_via", sa.String(16)))
        batch.create_check_constraint(
            "ck_users_admitted_via", "admitted_via IN ('invited', 'open')"
        )
    op.create_table(
        "desk_preferences",
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "automation_enabled", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "email_alerts_enabled",
            sa.Boolean,
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("verified_destination_ref", sa.String(64)),
        sa.Column("version", sa.Integer, nullable=False, server_default="0"),
        sa.Column("updated_at", sa.String(32), nullable=False),
    )
    op.create_table(
        "desk_dispatch_cursor",
        sa.Column("name", sa.String(32), primary_key=True),
        sa.Column("last_served_user_id", sa.String(36)),
        sa.Column("bars_synced_on", sa.Date),
        sa.Column("updated_at", sa.String(32), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("desk_dispatch_cursor")
    op.drop_table("desk_preferences")
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("ck_users_admitted_via", type_="check")
        batch.drop_column("admitted_via")
