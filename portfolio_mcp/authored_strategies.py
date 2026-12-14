"""Owner-authored strategies: a description plus menu rules, saved as revisions."""

import json
from collections.abc import Container
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.backtest.engine import BacktestError
from portfolio_mcp.backtest.rules import (
    RULES_STRATEGY,
    RuleSet,
    RulesStrategy,
    describe,
    parse_rules,
)
from portfolio_mcp.schema import StrategyRevisionRecord
from portfolio_mcp.strategy_revisions import STRATEGY_ID, params_json
from portfolio_mcp.tenancy import ScopedDatabase

MAX_DESCRIPTION = 2000


@dataclass(frozen=True)
class AuthoredRevision:
    strategy_id: str
    revision: int
    description: str
    rules: RuleSet
    created_at: datetime

    def strategy(self) -> RulesStrategy:
        return RulesStrategy(self.rules.canonical())

    def to_dict(self) -> dict[str, object]:
        return {
            "revision": self.revision,
            "description": self.description,
            "rules": self.rules.to_dict(),
            "rules_text": describe(self.rules),
            "created_at": self.created_at.isoformat(),
        }


def _authored(record: StrategyRevisionRecord) -> AuthoredRevision:
    rules = json.loads(json.loads(record.params_json)["rules"])
    return AuthoredRevision(
        record.strategy_id,
        record.revision,
        record.description or "",
        parse_rules(rules),
        record.created_at,
    )


def list_authored(
    database: ScopedDatabase, strategy_id: str | None = None
) -> dict[str, list[AuthoredRevision]]:
    """Authored strategies by id, each with its revisions newest first.

    An id counts as authored only when every revision it has is a rule set.
    """
    query = select(StrategyRevisionRecord).order_by(
        StrategyRevisionRecord.strategy_id, StrategyRevisionRecord.revision.desc()
    )
    if strategy_id is not None:
        query = query.where(StrategyRevisionRecord.strategy_id == strategy_id)
    with database.sessions() as session:
        records = session.scalars(query).all()
    grouped: dict[str, list[StrategyRevisionRecord]] = {}
    for record in records:
        grouped.setdefault(record.strategy_id, []).append(record)
    return {
        name: [_authored(record) for record in revisions]
        for name, revisions in grouped.items()
        if all(record.strategy == RULES_STRATEGY for record in revisions)
    }


def get_authored(
    database: ScopedDatabase, strategy_id: str, revision: int | None = None
) -> AuthoredRevision | None:
    """One saved revision of an authored strategy; the latest when none is named."""
    revisions = list_authored(database, strategy_id).get(strategy_id, [])
    if revision is None:
        return revisions[0] if revisions else None
    return next((saved for saved in revisions if saved.revision == revision), None)


def save_authored(
    database: ScopedDatabase,
    strategy_id: str,
    description: str,
    rules: object,
    reserved: Container[str] = (),
    expected_revision: int | None = None,
) -> AuthoredRevision:
    """Save a new immutable revision; earlier revisions are never changed.

    expected_revision is the number the owner was told this save would get.
    """
    if not STRATEGY_ID.fullmatch(strategy_id):
        raise BacktestError(
            "Name must be 1-64 letters, digits, '.', '_', ':' or '-', "
            "starting with a letter or digit"
        )
    if strategy_id in reserved or strategy_id == RULES_STRATEGY:
        raise BacktestError("That name belongs to a built-in strategy")
    description = description.strip()
    if not 1 <= len(description) <= MAX_DESCRIPTION:
        raise BacktestError(
            f"Description must be 1 to {MAX_DESCRIPTION} characters long"
        )
    parsed = parse_rules(rules)
    encoded = params_json({"rules": parsed.canonical()})
    try:
        with database.sessions.begin() as session:
            existing = session.scalars(
                select(StrategyRevisionRecord)
                .where(StrategyRevisionRecord.strategy_id == strategy_id)
                .order_by(StrategyRevisionRecord.revision.desc())
            ).all()
            if any(record.strategy != RULES_STRATEGY for record in existing):
                raise BacktestError("That name is already used by another strategy")
            latest = existing[0] if existing else None
            if (
                latest is not None
                and latest.params_json == encoded
                and latest.description == description
            ):
                raise BacktestError(f"Nothing changed since revision {latest.revision}")
            revision = (latest.revision if latest else 0) + 1
            if expected_revision == 1 and latest is not None:
                raise BacktestError(
                    "That name is already a saved strategy; "
                    "open it and edit it as a new revision"
                )
            if expected_revision not in (None, revision):
                raise BacktestError(
                    f"This save would be revision {revision}, "
                    f"not {expected_revision}; reload and review again"
                )
            record = StrategyRevisionRecord(
                strategy_id=strategy_id,
                revision=revision,
                strategy=RULES_STRATEGY,
                params_json=encoded,
                description=description,
                created_at=database.now(),
            )
            session.add(record)
            session.flush()
            return _authored(record)
    except IntegrityError as error:
        raise BacktestError(
            "Another save created this revision first; review and save again"
        ) from error
