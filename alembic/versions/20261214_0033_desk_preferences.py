import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic.script import Script, ScriptDirectory

from alembic import context, op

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
        sa.Column("destination_since", sa.String(32)),
        sa.Column("version", sa.Integer, nullable=False, server_default="0"),
        sa.Column("updated_at", sa.String(32), nullable=False),
    )
    op.create_table(
        "desk_dispatch_cursor",
        sa.Column("name", sa.String(32), primary_key=True),
        sa.Column("last_served_user_id", sa.String(36)),
        sa.Column("bars_synced_on", sa.Date),
        sa.Column("bars_sync_lease_until", sa.String(32)),
        sa.Column("updated_at", sa.String(32), nullable=False),
    )
    # The desk already synced today's bars under the owner's own scheduler.
    latest = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT trading_date, detail_json FROM desk_job_runs "
                "WHERE job = 'sync_bars' AND status = 'ok' "
                "ORDER BY trading_date DESC LIMIT 1"
            )
        )
        .first()
    )
    # A legacy sync that reported missing symbols was incomplete: sync again.
    if latest is not None and not json.loads(latest[1]).get("missing_symbols"):
        synced = latest[0]
        op.get_bind().execute(
            sa.text(
                "INSERT INTO desk_dispatch_cursor (name, bars_synced_on, updated_at) "
                "VALUES ('desk_tick', :synced, :now)"
            ),
            {"synced": synced, "now": datetime.now(UTC).isoformat()},
        )


def downgrade() -> None:
    # SQLite commits these drops even if a lower revision then refuses.
    # A downgrade that started above this revision has already asked them all.
    asked = context.config.attributes.pop("downgrade_refusals_asked", False)
    for script in [] if asked else _revisions_downgraded_below_this_one():
        refuse = getattr(script.module, "refuse_downgrade", None)
        if refuse is not None:
            refuse()
    op.drop_table("desk_dispatch_cursor")
    op.drop_table("desk_preferences")
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("ck_users_admitted_via", type_="check")
        batch.drop_column("admitted_via")


def _revisions_downgraded_below_this_one() -> list[Script]:
    scripts = ScriptDirectory.from_config(context.config)
    below = list(scripts.iterate_revisions(down_revision, "base"))
    target = context.get_revision_argument()
    if isinstance(target, tuple):
        target = target[0] if len(target) == 1 else None
    if target is None:
        return below
    try:
        destination = _destination(scripts, target)
    except Exception:
        return below
    if destination is None:
        return below
    kept = {
        script.revision for script in scripts.iterate_revisions(destination, "base")
    }
    return [script for script in below if script.revision not in kept]


def _destination(scripts: ScriptDirectory, target: str) -> str | None:
    relative = re.fullmatch(r"(.*)-(\d+)", target)
    if relative is None:
        found = scripts.get_revision(target)
        return found.revision if found is not None else None
    anchor = relative[1]
    if anchor in ("", "head", "heads", "current"):
        anchor = revision
    chain = list(scripts.iterate_revisions(anchor, "base"))
    steps = int(relative[2])
    return chain[steps].revision if steps < len(chain) else None
