"""One strategy id and revision shared by backtest runs, mandates and schedules."""

import json
import re
from collections.abc import Mapping
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from portfolio_mcp.schema import StrategyRevisionRecord

STRATEGY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


def params_json(params: Mapping[str, str]) -> str:
    return json.dumps(dict(params), sort_keys=True)


def latest_revision(session: Session, strategy_id: str) -> int | None:
    return session.scalar(
        select(func.max(StrategyRevisionRecord.revision)).where(
            StrategyRevisionRecord.strategy_id == strategy_id
        )
    )


def revision_exists(session: Session, strategy_id: str, revision: int) -> bool:
    found = session.scalar(
        select(StrategyRevisionRecord.revision).where(
            StrategyRevisionRecord.strategy_id == strategy_id,
            StrategyRevisionRecord.revision == revision,
        )
    )
    return found is not None


def resolve_revision(
    session: Session,
    strategy_id: str,
    strategy: str,
    params: Mapping[str, str],
    now: datetime,
) -> int:
    """The revision of strategy_id that means this factory and params.

    The same code and params always resolve to the same revision; anything
    else becomes the next one, so a revision never changes meaning.
    """
    encoded = params_json(params)
    # Authored revisions may share rules and differ in description: the newest.
    existing = session.scalar(
        select(func.max(StrategyRevisionRecord.revision)).where(
            StrategyRevisionRecord.strategy_id == strategy_id,
            StrategyRevisionRecord.strategy == strategy,
            StrategyRevisionRecord.params_json == encoded,
        )
    )
    if existing is not None:
        return existing
    revision = (latest_revision(session, strategy_id) or 0) + 1
    session.add(
        StrategyRevisionRecord(
            strategy_id=strategy_id,
            revision=revision,
            strategy=strategy,
            params_json=encoded,
            created_at=now,
        )
    )
    session.flush()
    return revision
