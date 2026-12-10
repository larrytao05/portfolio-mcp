from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261211_0027"
down_revision: str = "20261210_0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("strategy_revisions", sa.Column("description", sa.Text()))


def downgrade() -> None:
    with op.batch_alter_table("strategy_revisions") as batch_op:
        batch_op.drop_column("description")
