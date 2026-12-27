import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic.script import Script, ScriptDirectory

from alembic import context, op

revision: str = "20261227_0036"
down_revision: str = "20261226_0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "provider_app_credentials",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("provider", sa.String(32), primary_key=True),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column("nonce", sa.LargeBinary(12), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.String(32), nullable=False),
    )
    op.create_index(
        "ix_provider_app_credentials_user_id", "provider_app_credentials", ["user_id"]
    )


def downgrade() -> None:
    # SQLite commits this drop even if a lower revision then refuses.
    below = _revisions_downgraded_below_this_one()
    for script in below:
        refuse = getattr(script.module, "refuse_downgrade", None)
        if refuse is not None:
            refuse()
    # Relative targets count from this revision, so the next one must not recount.
    if below:
        context.config.attributes["downgrade_refusals_asked"] = len(below)
    op.drop_index(
        "ix_provider_app_credentials_user_id", table_name="provider_app_credentials"
    )
    op.drop_table("provider_app_credentials")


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
