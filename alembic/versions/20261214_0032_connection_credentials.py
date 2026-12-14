from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261214_0032"
down_revision: str = "20261214_0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEGACY_ALPACA = "provider_route = 'alpaca' AND credential_reference LIKE 'server_env:%'"
LEGACY_PAPER_ROUTES = (
    "FROM connections c JOIN account_routes r "
    "ON r.connection_id = c.id AND r.user_id = c.user_id "
    "WHERE c.provider_route = 'alpaca' "
    "AND c.credential_reference LIKE 'server_env:%' AND c.environment = 'paper'"
)


def _refuse_ambiguous_legacy_paper_links() -> None:
    bind = op.get_bind()
    ambiguous = bind.scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT c.user_id, c.id "
            f"{LEGACY_PAPER_ROUTES} GROUP BY c.user_id, c.id "
            "HAVING count(DISTINCT r.upstream_account_id) > 1) AS many"
        )
    ) or bind.scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT r.upstream_account_id "
            f"{LEGACY_PAPER_ROUTES} GROUP BY r.upstream_account_id "
            "HAVING count(*) > 1) AS shared"
        )
    )
    if ambiguous:
        raise RuntimeError(
            "Legacy Alpaca paper links are ambiguous; resolve them before upgrading"
        )


def _reserve_legacy_paper_bindings() -> None:
    op.execute(
        "UPDATE connections SET upstream_binding = 'alpaca:paper:' || ("
        "SELECT r.upstream_account_id FROM account_routes r "
        "WHERE r.connection_id = connections.id "
        "AND r.user_id = connections.user_id) "
        f"WHERE {LEGACY_ALPACA} AND environment = 'paper' AND EXISTS ("
        "SELECT 1 FROM account_routes r WHERE r.connection_id = connections.id "
        "AND r.user_id = connections.user_id)"
    )


def upgrade() -> None:
    _refuse_ambiguous_legacy_paper_links()
    with op.batch_alter_table("connections") as batch_op:
        batch_op.add_column(
            sa.Column(
                "credential_version", sa.Integer(), nullable=False, server_default="0"
            )
        )
        batch_op.add_column(sa.Column("upstream_binding", sa.String(160)))
        batch_op.create_unique_constraint(
            "uq_connections_upstream_binding", ["upstream_binding"]
        )
    op.create_table(
        "connection_credentials",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("connection_id", sa.String(128), primary_key=True),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column("nonce", sa.LargeBinary(12), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.String(32), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id", "connection_id"],
            ["connections.user_id", "connections.id"],
            name="fk_connection_credentials_owner",
        ),
    )
    op.create_index(
        "ix_connection_credentials_user_id", "connection_credentials", ["user_id"]
    )
    _reserve_legacy_paper_bindings()
    # Server-wide Alpaca keys stop working: each owner relinks with their own
    # paper keys, and trading stays off until they re-enable it.
    op.execute(
        "UPDATE account_routes SET trade_enabled = false, version = version + 1 "
        f"WHERE connection_id IN (SELECT id FROM connections WHERE {LEGACY_ALPACA})"
    )
    op.execute(
        "UPDATE connections SET active = false, "
        "credential_reference = 'relink_required', "
        "credential_version = credential_version + 1 "
        f"WHERE {LEGACY_ALPACA}"
    )


def refuse_downgrade() -> None:
    linked = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM connection_credentials")
    )
    if linked:
        raise RuntimeError(
            "Disconnect linked paper accounts before downgrading; "
            "the previous schema cannot hold per-user credentials"
        )


def downgrade() -> None:
    refuse_downgrade()
    op.execute(
        "UPDATE connections SET credential_reference = 'server_env:alpaca' "
        "WHERE provider_route = 'alpaca' AND credential_reference = 'relink_required'"
    )
    op.drop_index("ix_connection_credentials_user_id", "connection_credentials")
    op.drop_table("connection_credentials")
    with op.batch_alter_table("connections") as batch_op:
        batch_op.drop_constraint("uq_connections_upstream_binding", type_="unique")
        batch_op.drop_column("upstream_binding")
        batch_op.drop_column("credential_version")
