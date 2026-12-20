import os
import warnings
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.exc import SAWarning

from alembic import op
from portfolio_mcp.migration_guards import (
    ORDER_EVENT_GUARDS,
    create_postgresql_guard,
    create_postgresql_order_event_guards,
    drop_guard,
    is_postgresql,
)

revision: str = "20261214_0030"
down_revision: str = "20261214_0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BACKFILL_ENV = "PORTFOLIO_OWNERSHIP_BACKFILL_USER_ID"
_UNNAMED = {
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
}

# Parents first: composite references need the parent's (user_id, id) key.
OWNED = (
    "accounts",
    "connections",
    "refresh_runs",
    "order_drafts",
    "orders",
    "cancellation_requests",
    "strategy_mandates",
    "account_routes",
    "schwab_account_mappings",
    "mcp_authorizations",
    "order_authorizations",
    "order_events",
    "order_reconciliation_gates",
    "cancellation_attempts",
    "imported_cancellation_events",
    "bot_tokens",
    "research_theses",
    "mandate_orders",
    "backtest_runs",
    "strategy_revisions",
    "strategy_schedules",
    "pilot_schedules",
    "desk_job_runs",
    "desk_alerts",
)
NULLABLE_OWNED = ("bot_token_calls",)
INHERITED = (
    "positions",
    "daily_account_values",
    "activities",
    "account_capabilities",
    "refresh_provider_outcomes",
)
OWNER_KEYS = (
    "accounts",
    "connections",
    "refresh_runs",
    "order_drafts",
    "orders",
    "cancellation_requests",
    "strategy_mandates",
)
# (table, columns, parent, name)
OWNED_REFS = (
    ("orders", ("draft_id",), "order_drafts", "fk_orders_owner_draft"),
    (
        "cancellation_requests",
        ("order_id",),
        "orders",
        "fk_cancellation_requests_owner_order",
    ),
    (
        "account_routes",
        ("connection_id",),
        "connections",
        "fk_account_routes_owner_conn",
    ),
    (
        "schwab_account_mappings",
        ("account_id",),
        "accounts",
        "fk_schwab_mappings_owner_account",
    ),
    (
        "mcp_authorizations",
        ("target_draft_id",),
        "order_drafts",
        "fk_mcp_auth_owner_draft",
    ),
    (
        "mcp_authorizations",
        ("target_cancellation_request_id",),
        "cancellation_requests",
        "fk_mcp_auth_owner_request",
    ),
    ("mcp_authorizations", ("target_order_id",), "orders", "fk_mcp_auth_owner_order"),
    (
        "order_authorizations",
        ("draft_id",),
        "order_drafts",
        "fk_order_authorizations_owner_draft",
    ),
    ("order_events", ("draft_id",), "order_drafts", "fk_order_events_owner_draft"),
    ("order_events", ("order_id",), "orders", "fk_order_events_owner_order"),
    ("mandate_orders", ("draft_id",), "order_drafts", "fk_mandate_orders_owner_draft"),
    (
        "mandate_orders",
        ("mandate_id",),
        "strategy_mandates",
        "fk_mandate_orders_owner_mandate",
    ),
)
# Single-owner references the composite ones replace:
# (table, columns, parent, parent columns, ondelete, name).
LEGACY_FKS: tuple[
    tuple[str, tuple[str, ...], str, tuple[str, ...], str | None, str | None], ...
] = (
    ("orders", ("draft_id",), "order_drafts", ("id",), None, None),
    ("cancellation_requests", ("order_id",), "orders", ("id",), None, None),
    ("account_routes", ("connection_id",), "connections", ("id",), None, None),
    ("schwab_account_mappings", ("account_id",), "accounts", ("id",), None, None),
    ("mcp_authorizations", ("target_draft_id",), "order_drafts", ("id",), None, None),
    (
        "mcp_authorizations",
        ("target_cancellation_request_id",),
        "cancellation_requests",
        ("id",),
        None,
        "fk_mcp_authorizations_target_cancellation_request_id",
    ),
    (
        "mcp_authorizations",
        ("target_order_id",),
        "orders",
        ("id",),
        None,
        "fk_mcp_authorizations_target_order_id",
    ),
    ("order_authorizations", ("draft_id",), "order_drafts", ("id",), None, None),
    ("order_events", ("draft_id",), "order_drafts", ("id",), "RESTRICT", None),
    ("order_events", ("order_id",), "orders", ("id",), "RESTRICT", None),
    ("mandate_orders", ("draft_id",), "order_drafts", ("id",), None, None),
    ("mandate_orders", ("mandate_id",), "strategy_mandates", ("id",), None, None),
    (
        "imported_cancellation_events",
        ("account_id", "broker_order_id"),
        "cancellation_attempts",
        ("account_id", "broker_order_id"),
        None,
        None,
    ),
)
# (table, old sqlite name, old postgres name, new name, new columns)
TENANT_UNIQUES = (
    (
        "order_reconciliation_gates",
        "uq_order_reconciliation_gates_provider_account_id",
        "order_reconciliation_gates_provider_account_id_key",
        "uq_order_reconciliation_gates_owner",
        ("user_id", "provider", "account_id"),
    ),
    (
        "backtest_runs",
        "uq_backtest_runs_strategy_id_trial",
        "uq_backtest_runs_strategy_id_trial",
        "uq_backtest_runs_strategy_id_trial",
        ("user_id", "strategy_id", "trial_number"),
    ),
    (
        "desk_job_runs",
        "uq_desk_job_runs_trading_date_job_key",
        "desk_job_runs_trading_date_job_key_key",
        "uq_desk_job_runs_owner",
        ("user_id", "trading_date", "job", "key"),
    ),
    (
        "desk_alerts",
        "uq_desk_alerts_trading_date_job_key_code",
        "desk_alerts_trading_date_job_key_code_key",
        "uq_desk_alerts_owner",
        ("user_id", "trading_date", "job", "key", "code"),
    ),
)
TENANT_UNIQUES += (
    (
        "schwab_account_mappings",
        "uq_schwab_account_mappings_schwab_account_hash",
        "schwab_account_mappings_schwab_account_hash_key",
        "uq_schwab_account_mappings_owner_hash",
        ("user_id", "schwab_account_hash"),
    ),
)
TENANT_PRIMARY_KEYS = {
    "strategy_revisions": ("user_id", "strategy_id", "revision"),
    "strategy_schedules": ("user_id", "strategy_id"),
    "pilot_schedules": ("user_id", "strategy_id"),
}
OLD_PRIMARY_KEYS = {
    "strategy_revisions": ("strategy_id", "revision"),
    "strategy_schedules": ("strategy_id",),
    "pilot_schedules": ("strategy_id",),
}
# (index, table, old columns, new columns, partial where)
TENANT_INDEXES = (
    (
        "ix_bot_tokens_active_name",
        "bot_tokens",
        ("name",),
        ("user_id", "name"),
        "revoked_at IS NULL",
    ),
    (
        "ix_schwab_account_mappings_hash",
        "schwab_account_mappings",
        ("schwab_account_hash",),
        ("user_id", "schwab_account_hash"),
        None,
    ),
    (
        "ix_strategy_mandates_strategy_account",
        "strategy_mandates",
        ("strategy_id", "account_id"),
        ("user_id", "strategy_id", "account_id"),
        None,
    ),
)
IMPORTED_GUARDS = (
    ("imported_cancellation_events_no_update", "imported_cancellation_events"),
    ("imported_cancellation_events_no_delete", "imported_cancellation_events"),
    ("imported_cancellation_events_validate_refs", "imported_cancellation_events"),
    ("cancellation_attempts_restrict_identity_change", "cancellation_attempts"),
    ("cancellation_attempts_restrict_delete", "cancellation_attempts"),
)


class OwnershipMigrationError(RuntimeError):
    pass


def _count(table: str) -> int:
    return op.get_bind().execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()


def _has_private_rows() -> bool:
    return any(_count(table) for table in (*OWNED, *NULLABLE_OWNED, *INHERITED))


def _backfill_owner() -> str | None:
    if not _has_private_rows():
        return None
    owners = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT id, issuer, subject, enabled, verified_at FROM users "
                "WHERE is_legacy_owner"
            )
        )
        .all()
    )
    if len(owners) != 1:
        raise OwnershipMigrationError(
            "Existing desk data needs exactly one bound owner before migrating: run "
            "`python -m portfolio_mcp.database upgrade --to 20261214_0029`, then "
            "`python -m portfolio_mcp.users bind-owner`"
        )
    owner_id, issuer, subject, enabled, verified_at = owners[0]
    if not enabled:
        raise OwnershipMigrationError("The bound owner must be enabled")
    if verified_at is None:
        raise OwnershipMigrationError(
            "The bound owner must sign in once on the 20261214_0029 release to "
            "verify the binding before existing desk data is assigned to it"
        )
    expected_issuer = (os.environ.get("PORTFOLIO_OWNER_ISSUER") or "").strip().rstrip(
        "/"
    ) or "https://accounts.google.com"
    expected_subject = (os.environ.get("PORTFOLIO_OWNER_GOOGLE_SUBJECT") or "").strip()
    if (expected_issuer, expected_subject) != (issuer, subject):
        raise OwnershipMigrationError(
            "The bound owner does not match the configured owner identity: set "
            "PORTFOLIO_OWNER_GOOGLE_SUBJECT to the owner's Google account ID"
        )
    if (os.environ.get(BACKFILL_ENV) or "").strip() != owner_id:
        raise OwnershipMigrationError(
            f"Set {BACKFILL_ENV} to the bound owner's user id to assign existing "
            "desk data to that owner"
        )
    return str(owner_id)


# Each check counts rows that would break once every row shares one owner.
_INCONSISTENT_EVENTS = (
    (
        "order_events whose account differs from their draft's",
        "SELECT count(*) FROM order_events e JOIN order_drafts d ON d.id = e.draft_id "
        "WHERE e.account_id IS NOT NULL AND e.account_id <> d.account_id",
    ),
    (
        "order_events whose order belongs to another draft or account",
        "SELECT count(*) FROM order_events e JOIN orders o ON o.id = e.order_id "
        "WHERE (e.draft_id IS NOT NULL AND o.draft_id <> e.draft_id) "
        "OR (e.account_id IS NOT NULL AND o.account_id <> e.account_id)",
    ),
)


def _lock_for_maintenance() -> None:
    if is_postgresql():
        tables = ", ".join(("users", *OWNED, *NULLABLE_OWNED, *INHERITED))
        op.execute(f"LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE")
        return
    # Takes SQLite's write lock for the whole migration transaction.
    op.execute("UPDATE alembic_version SET version_num = version_num")


def _row_counts() -> dict[str, int]:
    return {table: _count(table) for table in (*OWNED, *NULLABLE_OWNED, *INHERITED)}


def _refuse_inconsistent_parents() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table in (*OWNED, *NULLABLE_OWNED, *INHERITED):
        for fk in inspector.get_foreign_keys(table):
            columns = fk["constrained_columns"]
            parent = fk["referred_table"]
            present = " AND ".join(f"c.{column} IS NOT NULL" for column in columns)
            match = " AND ".join(
                f"p.{referred} = c.{column}"
                for column, referred in zip(columns, fk["referred_columns"])
            )
            orphans = bind.execute(
                sa.text(
                    f"SELECT count(*) FROM {table} c WHERE {present} AND NOT EXISTS "
                    f"(SELECT 1 FROM {parent} p WHERE {match})"
                )
            ).scalar_one()
            if orphans:
                raise OwnershipMigrationError(
                    f"{orphans} {table} row(s) reference missing {parent} rows "
                    f"through {', '.join(columns)}; repair them before migrating"
                )
    for label, query in _INCONSISTENT_EVENTS:
        if bind.execute(sa.text(query)).scalar_one():
            raise OwnershipMigrationError(
                f"Found {label}; repair them before migrating"
            )


def _add_owner_column(table: str, owner_id: str | None) -> None:
    # A column default assigns existing rows in DDL, so append-only rows are
    # never updated and their guards stay armed while ownership is added.
    default = None
    if owner_id is not None:
        default = sa.text("'" + owner_id.replace("'", "''") + "'")
    op.add_column(
        table,
        sa.Column("user_id", sa.String(36), nullable=True, server_default=default),
    )


def _verify_backfill(owner_id: str, counts: dict[str, int]) -> None:
    bind = op.get_bind()
    for table, before in counts.items():
        if _count(table) != before:
            raise OwnershipMigrationError(f"{table} row count changed while migrating")
    for table in OWNED:
        stray = bind.execute(
            sa.text(f"SELECT count(*) FROM {table} WHERE user_id <> :owner"),
            {"owner": owner_id},
        ).scalar_one()
        if stray:
            raise OwnershipMigrationError(f"{table} has rows outside the owner")


def _drop_guards() -> None:
    for name, table in ORDER_EVENT_GUARDS:
        drop_guard(name, table)
    for name, table in IMPORTED_GUARDS:
        drop_guard(name, table)


def upgrade() -> None:
    _lock_for_maintenance()
    owner_id = _backfill_owner()
    counts = _row_counts()
    if owner_id is not None:
        _refuse_inconsistent_parents()
    for table in OWNED:
        _add_owner_column(table, owner_id)
    op.add_column("bot_token_calls", sa.Column("user_id", sa.String(36), nullable=True))
    if owner_id is not None:
        # Audit calls are not append-only; unattributable ones stay unowned.
        op.get_bind().execute(
            sa.text(
                "UPDATE bot_token_calls SET user_id = :owner "
                "WHERE token_id IN (SELECT id FROM bot_tokens)"
            ),
            {"owner": owner_id},
        )
    _drop_guards()
    if is_postgresql():
        _constrain_postgresql()
    else:
        _constrain_sqlite()
    _create_owned_guards()
    if owner_id is not None:
        _verify_backfill(owner_id, counts)


def _refs_for(table: str) -> list[tuple[tuple[str, ...], str, str]]:
    return [(cols, parent, name) for t, cols, parent, name in OWNED_REFS if t == table]


def _legacy_fk_names(table: str) -> list[str]:
    wanted = {(cols, parent) for t, cols, parent, *_ in LEGACY_FKS if t == table}
    return [
        fk["name"] or f"fk_{table}_{fk['constrained_columns'][0]}"
        for fk in sa.inspect(op.get_bind()).get_foreign_keys(table)
        if (tuple(fk["constrained_columns"]), fk["referred_table"]) in wanted
    ]


def _constrain_postgresql() -> None:
    for table in dict.fromkeys(t for t, *_ in LEGACY_FKS):
        for name in _legacy_fk_names(table):
            op.drop_constraint(name, table, type_="foreignkey")
    for table in (*OWNED, *NULLABLE_OWNED):
        if table in OWNED:
            op.alter_column(table, "user_id", nullable=False, server_default=None)
        op.create_foreign_key(f"fk_{table}_user", table, "users", ["user_id"], ["id"])
        op.create_index(f"ix_{table}_user_id", table, ["user_id"])
    for table in OWNER_KEYS:
        op.create_unique_constraint(f"uq_{table}_owner_id", table, ["user_id", "id"])
    for table, columns, parent, name in OWNED_REFS:
        op.create_foreign_key(
            name, table, parent, ["user_id", *columns], ["user_id", "id"]
        )
    for table, _, old, new, columns in TENANT_UNIQUES:
        op.drop_constraint(old, table, type_="unique")
        op.create_unique_constraint(new, table, list(columns))
    for table, columns in TENANT_PRIMARY_KEYS.items():
        op.drop_constraint(f"{table}_pkey", table, type_="primary")
        op.create_primary_key(f"{table}_pkey", table, list(columns))
    for name, table, _, columns, where in TENANT_INDEXES:
        op.drop_index(name, table_name=table)
        _create_index(name, table, columns, where)


def _create_index(
    name: str, table: str, columns: Sequence[str], where: str | None
) -> None:
    op.create_index(
        name,
        table,
        list(columns),
        unique=True,
        sqlite_where=sa.text(where) if where else None,
        postgresql_where=sa.text(where) if where else None,
    )


def _constrain_sqlite() -> None:
    uniques = {table: (old, new, cols) for table, old, _, new, cols in TENANT_UNIQUES}
    indexes = {
        table: (name, cols, where) for name, table, _, cols, where in TENANT_INDEXES
    }
    for table in (*OWNED, *NULLABLE_OWNED):
        if table in indexes:
            op.drop_index(indexes[table][0], table_name=table)
        legacy = _legacy_fk_names(table)
        with (
            warnings.catch_warnings(),
            op.batch_alter_table(
                table, recreate="always", naming_convention=_UNNAMED
            ) as batch_op,
        ):
            warnings.simplefilter("ignore", SAWarning)
            for name in legacy:
                batch_op.drop_constraint(name, type_="foreignkey")
            batch_op.alter_column(
                "user_id",
                existing_type=sa.String(36),
                nullable=table in NULLABLE_OWNED,
                server_default=None,
            )
            batch_op.create_foreign_key(
                f"fk_{table}_user", "users", ["user_id"], ["id"]
            )
            batch_op.create_index(f"ix_{table}_user_id", ["user_id"])
            if table in OWNER_KEYS:
                batch_op.create_unique_constraint(
                    f"uq_{table}_owner_id", ["user_id", "id"]
                )
            for columns, parent, name in _refs_for(table):
                batch_op.create_foreign_key(
                    name, parent, ["user_id", *columns], ["user_id", "id"]
                )
            if table in uniques:
                old, new, columns = uniques[table]
                batch_op.drop_constraint(old, type_="unique")
                batch_op.create_unique_constraint(new, list(columns))
            if table in TENANT_PRIMARY_KEYS:
                for column in OLD_PRIMARY_KEYS[table]:
                    batch_op.alter_column(
                        column,
                        existing_type=sa.Integer()
                        if column == "revision"
                        else sa.String(64),
                        nullable=False,
                    )
                batch_op.create_primary_key(
                    f"pk_{table}", list(TENANT_PRIMARY_KEYS[table])
                )
        if table in indexes:
            name, columns, where = indexes[table]
            _create_index(name, table, columns, where)


_SAME_OWNER_EVENT_CHECKS = (
    (
        "invalid order event draft reference",
        "NEW.draft_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM order_drafts "
        "WHERE id = NEW.draft_id AND user_id = NEW.user_id)",
    ),
    (
        "invalid order event account reference",
        "NEW.draft_id IS NOT NULL AND NEW.account_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM order_drafts "
        "WHERE id = NEW.draft_id AND account_id = NEW.account_id)",
    ),
    (
        "invalid order event order reference",
        "NEW.order_id IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM orders WHERE id = NEW.order_id AND user_id = NEW.user_id "
        "AND (NEW.draft_id IS NULL OR draft_id = NEW.draft_id) "
        "AND (NEW.account_id IS NULL OR account_id = NEW.account_id))",
    ),
)
_SAME_OWNER_IMPORT_CHECK = (
    "invalid cancellation attempt reference",
    "NOT EXISTS (SELECT 1 FROM cancellation_attempts "
    "WHERE account_id = NEW.account_id AND broker_order_id = NEW.broker_order_id "
    "AND user_id = NEW.user_id)",
)
_EVENTS_EXIST = (
    "EXISTS (SELECT 1 FROM imported_cancellation_events "
    "WHERE account_id = OLD.account_id AND broker_order_id = OLD.broker_order_id)"
)
# (name, table, event, checks); a None condition always raises.
_GUARDS: tuple[tuple[str, str, str, tuple[tuple[str, str | None], ...]], ...] = (
    (
        "order_events_no_update",
        "order_events",
        "BEFORE UPDATE",
        (("order_events are append-only", None),),
    ),
    (
        "order_events_no_delete",
        "order_events",
        "BEFORE DELETE",
        (("order_events are append-only", None),),
    ),
    (
        "order_events_validate_refs",
        "order_events",
        "BEFORE INSERT",
        _SAME_OWNER_EVENT_CHECKS,
    ),
    (
        "order_events_restrict_draft_delete",
        "order_drafts",
        "BEFORE DELETE",
        (
            (
                "draft has append-only order events",
                "EXISTS (SELECT 1 FROM order_events WHERE draft_id = OLD.id)",
            ),
        ),
    ),
    (
        "order_events_restrict_order_delete",
        "orders",
        "BEFORE DELETE",
        (
            (
                "order has append-only order events",
                "EXISTS (SELECT 1 FROM order_events WHERE order_id = OLD.id)",
            ),
        ),
    ),
    (
        "imported_cancellation_events_no_update",
        "imported_cancellation_events",
        "BEFORE UPDATE",
        (("imported cancellation events are append-only", None),),
    ),
    (
        "imported_cancellation_events_no_delete",
        "imported_cancellation_events",
        "BEFORE DELETE",
        (("imported cancellation events are append-only", None),),
    ),
    (
        "imported_cancellation_events_validate_refs",
        "imported_cancellation_events",
        "BEFORE INSERT",
        (_SAME_OWNER_IMPORT_CHECK,),
    ),
    (
        "cancellation_attempts_restrict_identity_change",
        "cancellation_attempts",
        "BEFORE UPDATE OF account_id, broker_order_id, user_id",
        (("cancellation attempt has append-only events", _EVENTS_EXIST),),
    ),
    (
        "cancellation_attempts_restrict_delete",
        "cancellation_attempts",
        "BEFORE DELETE",
        (("cancellation attempt has append-only events", _EVENTS_EXIST),),
    ),
)


def _create_owned_guards() -> None:
    for name, table, event, checks in _GUARDS:
        if is_postgresql():
            create_postgresql_guard(name, table, event, list(checks))
            continue
        _create_sqlite_guard(name, table, event, checks)


def _create_sqlite_guard(
    name: str, table: str, event: str, checks: Sequence[tuple[str, str | None]]
) -> None:
    timing, _, operation = event.partition(" ")
    body = " ".join(
        f"SELECT RAISE(ABORT, '{message}')"
        + (f" WHERE {condition};" if condition else ";")
        for message, condition in checks
    )
    op.execute(
        f"CREATE TRIGGER {name} {timing} {operation} ON {table} BEGIN {body} END"
    )


def _rows_beyond_owner() -> int:
    bind = op.get_bind()
    owner = bind.execute(
        sa.text("SELECT id FROM users WHERE is_legacy_owner AND enabled")
    ).scalar()
    total = 0
    for table in (*OWNED, *NULLABLE_OWNED):
        query = f"SELECT count(*) FROM {table} WHERE user_id IS NOT NULL"
        if owner is not None:
            query += " AND user_id <> :owner"
        total += bind.execute(sa.text(query), {"owner": owner}).scalar_one()
    return total


def refuse_downgrade() -> None:
    _lock_for_maintenance()
    if _rows_beyond_owner():
        raise OwnershipMigrationError(
            "Refusing to merge other users' desk data into one shared desk"
        )


def downgrade() -> None:
    refuse_downgrade()
    for name, table, _, _ in _GUARDS:
        drop_guard(name, table)
    if is_postgresql():
        _unconstrain_postgresql()
    else:
        _unconstrain_sqlite()
    _restore_original_guards()


def _unconstrain_postgresql() -> None:
    for name, table, columns, _, where in TENANT_INDEXES:
        op.drop_index(name, table_name=table)
        _create_index(name, table, columns, where)
    for table, columns in OLD_PRIMARY_KEYS.items():
        op.drop_constraint(f"{table}_pkey", table, type_="primary")
        op.create_primary_key(f"{table}_pkey", table, list(columns))
    for table, _, old, new, columns in TENANT_UNIQUES:
        op.drop_constraint(new, table, type_="unique")
        op.create_unique_constraint(old, table, [c for c in columns if c != "user_id"])
    for table, _, _, name in reversed(OWNED_REFS):
        op.drop_constraint(name, table, type_="foreignkey")
    for table, columns, parent, parent_columns, ondelete, name in LEGACY_FKS:
        op.create_foreign_key(
            name, table, parent, list(columns), list(parent_columns), ondelete=ondelete
        )
    for table in OWNER_KEYS:
        op.drop_constraint(f"uq_{table}_owner_id", table, type_="unique")
    for table in (*OWNED, *NULLABLE_OWNED):
        op.drop_index(f"ix_{table}_user_id", table_name=table)
        op.drop_constraint(f"fk_{table}_user", table, type_="foreignkey")
        op.drop_column(table, "user_id")


def _unconstrain_sqlite() -> None:
    uniques = {table: (old, new, cols) for table, old, _, new, cols in TENANT_UNIQUES}
    indexes = {
        table: (name, cols, where) for name, table, cols, _, where in TENANT_INDEXES
    }
    for table in reversed((*OWNED, *NULLABLE_OWNED)):
        if table in indexes:
            op.drop_index(indexes[table][0], table_name=table)
        with (
            warnings.catch_warnings(),
            op.batch_alter_table(table, recreate="always") as batch_op,
        ):
            warnings.simplefilter("ignore", SAWarning)
            for _, _, name in _refs_for(table):
                batch_op.drop_constraint(name, type_="foreignkey")
            for t, columns, parent, parent_columns, ondelete, name in LEGACY_FKS:
                if t == table:
                    batch_op.create_foreign_key(
                        name or f"fk_{table}_{columns[0]}",
                        parent,
                        list(columns),
                        list(parent_columns),
                        ondelete=ondelete,
                    )
            if table in OWNER_KEYS:
                batch_op.drop_constraint(f"uq_{table}_owner_id", type_="unique")
            if table in uniques:
                old, new, columns = uniques[table]
                batch_op.drop_constraint(new, type_="unique")
                batch_op.create_unique_constraint(
                    old, [c for c in columns if c != "user_id"]
                )
            if table in OLD_PRIMARY_KEYS:
                batch_op.create_primary_key(
                    f"pk_{table}", list(OLD_PRIMARY_KEYS[table])
                )
            batch_op.drop_index(f"ix_{table}_user_id")
            batch_op.drop_constraint(f"fk_{table}_user", type_="foreignkey")
            batch_op.drop_column("user_id")
        if table in indexes:
            name, columns, where = indexes[table]
            _create_index(name, table, columns, where)


def _restore_original_guards() -> None:
    if is_postgresql():
        create_postgresql_order_event_guards()
    for name, table, event, checks in _GUARDS:
        if name in dict(ORDER_EVENT_GUARDS) and is_postgresql():
            continue
        original = _original_checks(name, checks)
        if is_postgresql():
            create_postgresql_guard(
                name, table, event.replace(", user_id", ""), original
            )
        else:
            _create_sqlite_guard(name, table, event.replace(", user_id", ""), original)


def _original_checks(
    name: str, checks: Sequence[tuple[str, str | None]]
) -> list[tuple[str, str | None]]:
    return [
        (
            message,
            condition.replace(" AND user_id = NEW.user_id", "") if condition else None,
        )
        for message, condition in checks
    ]
