from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261214_0031"
down_revision: str = "20261214_0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SETTINGS_COLUMNS = (
    "live_trading_enabled",
    "kill_switch_active",
    "max_order_shares",
    "max_order_notional_usd",
    "updated_at",
    "version",
    "pilot_only",
)
RISK_COLUMNS = (
    "max_position_weight",
    "max_daily_loss_pct",
    "max_drawdown_pct",
    "updated_at",
    "version",
)
TABLES = {"trading_settings": SETTINGS_COLUMNS, "risk_limits": RISK_COLUMNS}


class ControlsMigrationError(RuntimeError):
    pass


def _settings_table(name: str, key: sa.Column) -> None:
    op.create_table(
        name,
        key,
        sa.Column("live_trading_enabled", sa.Boolean, nullable=False),
        sa.Column("kill_switch_active", sa.Boolean, nullable=False),
        sa.Column("max_order_shares", sa.Text),
        sa.Column("max_order_notional_usd", sa.Text),
        sa.Column("updated_at", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("pilot_only", sa.Boolean, nullable=False, server_default=sa.false()),
    )


def _risk_table(name: str, key: sa.Column) -> None:
    op.create_table(
        name,
        key,
        sa.Column("max_position_weight", sa.Text),
        sa.Column("max_daily_loss_pct", sa.Text),
        sa.Column("max_drawdown_pct", sa.Text),
        sa.Column("updated_at", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
    )


def _user_key() -> sa.Column:
    return sa.Column(
        "user_id", sa.String(36), sa.ForeignKey("users.id"), primary_key=True
    )


def _singleton_key() -> sa.Column:
    return sa.Column("id", sa.Integer, primary_key=True)


def _scalar(sql: str, **params: object) -> object:
    return op.get_bind().execute(sa.text(sql), params).scalar()


def _desk_owner() -> str:
    owners = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT id FROM users WHERE is_legacy_owner AND enabled "
                "AND verified_at IS NOT NULL"
            )
        )
        .scalars()
        .all()
    )
    if len(owners) != 1:
        raise ControlsMigrationError(
            "Saved trading controls need exactly one enabled, signed-in owner "
            "before migrating"
        )
    return str(owners[0])


def _lock_controls() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text("LOCK TABLE trading_settings, risk_limits IN ACCESS EXCLUSIVE MODE")
        )


def upgrade() -> None:
    _lock_controls()
    owner_id: str | None = None
    for table in TABLES:
        extra = _scalar(f"SELECT count(*) FROM {table} WHERE id <> 1")
        if extra:
            raise ControlsMigrationError(f"{table} has unexpected extra rows")
        if _scalar(f"SELECT count(*) FROM {table}") and owner_id is None:
            owner_id = _desk_owner()
    creators = {"trading_settings": _settings_table, "risk_limits": _risk_table}
    for table, columns in TABLES.items():
        names = ", ".join(columns)
        bind = op.get_bind()
        staged = f"{table}_staged"
        creators[table](staged, _user_key())
        if owner_id is not None:
            bind.execute(
                sa.text(
                    f"INSERT INTO {staged} (user_id, {names}) "
                    f"SELECT :owner, {names} FROM {table} WHERE id = 1"
                ),
                {"owner": owner_id},
            )
        op.drop_table(table)
        op.rename_table(staged, table)


def refuse_downgrade() -> None:
    _lock_controls()
    owner_rows = {
        table: _scalar(
            f"SELECT count(*) FROM {table} t JOIN users u ON u.id = t.user_id "
            "WHERE u.is_legacy_owner"
        )
        for table in TABLES
    }
    for table in TABLES:
        if _scalar(f"SELECT count(*) FROM {table}") != owner_rows[table]:
            raise ControlsMigrationError(f"Refusing to drop other users' saved {table}")


def downgrade() -> None:
    refuse_downgrade()
    creators = {"trading_settings": _settings_table, "risk_limits": _risk_table}
    for table, columns in TABLES.items():
        names = ", ".join(columns)
        staged = f"{table}_staged"
        creators[table](staged, _singleton_key())
        op.get_bind().execute(
            sa.text(
                f"INSERT INTO {staged} (id, {names}) "
                f"SELECT 1, {names} FROM {table} t JOIN users u ON u.id = t.user_id "
                "WHERE u.is_legacy_owner"
            )
        )
        op.drop_table(table)
        op.rename_table(staged, table)
