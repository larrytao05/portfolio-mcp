from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from portfolio_mcp.migration_guards import is_postgresql

revision: str = "20261210_0026"
down_revision: str = "20261210_0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UNNAMED = {"uq": "uq_%(table_name)s_%(column_0_N_name)s"}
_OLD_UNIQUE = "uq_backtest_runs_strategy_trial_number"
_OLD_UNIQUE_POSTGRESQL = "backtest_runs_strategy_trial_number_key"
_NEW_UNIQUE = "uq_backtest_runs_strategy_id_trial"


def upgrade() -> None:
    op.create_table(
        "strategy_revisions",
        sa.Column("strategy_id", sa.String(64), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("strategy", sa.String(64), nullable=False),
        sa.Column("params_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
    )
    op.add_column("backtest_runs", sa.Column("strategy_id", sa.String(64)))
    op.add_column("backtest_runs", sa.Column("strategy_revision", sa.Integer()))
    op.add_column("strategy_schedules", sa.Column("strategy_revision", sa.Integer()))
    op.add_column("strategy_mandates", sa.Column("strategy_revision", sa.Integer()))
    _backfill()
    if is_postgresql():
        op.drop_constraint(_OLD_UNIQUE_POSTGRESQL, "backtest_runs", type_="unique")
        op.alter_column("backtest_runs", "strategy_id", nullable=False)
        op.alter_column("backtest_runs", "strategy_revision", nullable=False)
        op.create_unique_constraint(
            _NEW_UNIQUE, "backtest_runs", ["strategy_id", "trial_number"]
        )
    else:
        with op.batch_alter_table(
            "backtest_runs", naming_convention=_UNNAMED
        ) as batch_op:
            batch_op.drop_constraint(_OLD_UNIQUE, type_="unique")
            batch_op.alter_column("strategy_id", nullable=False)
            batch_op.alter_column("strategy_revision", nullable=False)
            batch_op.create_unique_constraint(
                _NEW_UNIQUE, ["strategy_id", "trial_number"]
            )
    with op.batch_alter_table("strategy_schedules") as batch_op:
        batch_op.alter_column(
            "strategy_revision", existing_type=sa.Integer(), nullable=False
        )


def downgrade() -> None:
    # Trials were counted per strategy_id; the old constraint is per factory.
    bind = op.get_bind()
    counts: dict[str, int] = {}
    for run_id, strategy in bind.execute(
        sa.text("SELECT id, strategy FROM backtest_runs ORDER BY id")
    ).all():
        counts[strategy] = counts.get(strategy, 0) + 1
        bind.execute(
            sa.text("UPDATE backtest_runs SET trial_number = :n WHERE id = :id"),
            {"n": -counts[strategy], "id": run_id},
        )
    bind.execute(sa.text("UPDATE backtest_runs SET trial_number = -trial_number"))
    with op.batch_alter_table("strategy_mandates") as batch_op:
        batch_op.drop_column("strategy_revision")
    with op.batch_alter_table("strategy_schedules") as batch_op:
        batch_op.drop_column("strategy_revision")
    with op.batch_alter_table("backtest_runs") as batch_op:
        batch_op.drop_constraint(_NEW_UNIQUE, type_="unique")
        batch_op.drop_column("strategy_id")
        batch_op.drop_column("strategy_revision")
        batch_op.create_unique_constraint(
            _OLD_UNIQUE_POSTGRESQL if is_postgresql() else _OLD_UNIQUE,
            ["strategy", "trial_number"],
        )
    op.drop_table("strategy_revisions")


def _backfill() -> None:
    """Existing runs were grouped by factory name, so that name is their id."""
    bind = op.get_bind()
    revisions: dict[str, list[tuple[str, str]]] = {}
    created: dict[tuple[str, int], str] = {}

    def resolve(strategy_id: str, strategy: str, params: str, at: str) -> int:
        known = revisions.setdefault(strategy_id, [])
        if (strategy, params) not in known:
            known.append((strategy, params))
            created[(strategy_id, len(known))] = at
        return known.index((strategy, params)) + 1

    for run_id, strategy, params, at in bind.execute(
        sa.text(
            "SELECT id, strategy, params, created_at FROM backtest_runs ORDER BY id"
        )
    ).all():
        bind.execute(
            sa.text(
                "UPDATE backtest_runs SET strategy_id = :strategy, "
                "strategy_revision = :revision WHERE id = :id"
            ),
            {
                "strategy": strategy,
                "revision": resolve(strategy, strategy, params, at),
                "id": run_id,
            },
        )
    for strategy_id, strategy, params, at in bind.execute(
        sa.text(
            "SELECT strategy_id, strategy, params_json, updated_at "
            "FROM strategy_schedules ORDER BY strategy_id"
        )
    ).all():
        number = resolve(strategy_id, strategy, params, at)
        for table in ("strategy_schedules", "strategy_mandates"):
            bind.execute(
                sa.text(
                    f"UPDATE {table} SET strategy_revision = :revision "
                    "WHERE strategy_id = :strategy_id"
                ),
                {"revision": number, "strategy_id": strategy_id},
            )
    for strategy_id, known in revisions.items():
        for number, (strategy, params) in enumerate(known, start=1):
            bind.execute(
                sa.text(
                    "INSERT INTO strategy_revisions "
                    "(strategy_id, revision, strategy, params_json, created_at) "
                    "VALUES (:strategy_id, :revision, :strategy, :params, :at)"
                ),
                {
                    "strategy_id": strategy_id,
                    "revision": number,
                    "strategy": strategy,
                    "params": params,
                    "at": created[(strategy_id, number)],
                },
            )
