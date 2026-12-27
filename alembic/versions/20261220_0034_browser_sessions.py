import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic.script import Script, ScriptDirectory

from alembic import context, op

revision: str = "20261220_0034"
down_revision: str = "20261214_0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "browser_sessions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("expires_at", sa.String(32), nullable=False),
        sa.Column("revoked_at", sa.String(32)),
    )
    op.create_index("ix_browser_sessions_user_id", "browser_sessions", ["user_id"])


def downgrade() -> None:
    # SQLite commits this drop even if a lower revision then refuses.
    # A downgrade that started above this revision has already asked them all.
    asked = context.config.attributes.pop("downgrade_refusals_asked", None)
    below = [] if asked is not None else _revisions_downgraded_below_this_one()
    for script in below:
        refuse = getattr(script.module, "refuse_downgrade", None)
        if refuse is not None:
            refuse()
    # Relative targets count from this revision, so the next one must not recount.
    if asked or below:
        context.config.attributes["downgrade_refusals_asked"] = True
    op.drop_index("ix_browser_sessions_user_id", table_name="browser_sessions")
    op.drop_table("browser_sessions")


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
