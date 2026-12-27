import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic.script import Script, ScriptDirectory

from alembic import context, op

revision: str = "20261226_0035"
down_revision: str = "20261220_0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("account_routes", sa.Column("nickname", sa.String(60)))


def downgrade() -> None:
    # SQLite commits this drop even if a lower revision then refuses.
    # A downgrade that started above this revision has already asked them all.
    # It passes how many revisions below itself are being downgraded.
    asked = context.config.attributes.pop("downgrade_refusals_asked", None)
    if asked is None:
        below = _revisions_downgraded_below_this_one()
        for script in below:
            refuse = getattr(script.module, "refuse_downgrade", None)
            if refuse is not None:
                refuse()
        remaining = len(below)
    else:
        remaining = asked - 1
    # Relative targets count from this revision, so the next one must not recount.
    # The next revision clears this, and passes it on only if one below it runs.
    if remaining:
        context.config.attributes["downgrade_refusals_asked"] = remaining > 1
    op.drop_column("account_routes", "nickname")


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
