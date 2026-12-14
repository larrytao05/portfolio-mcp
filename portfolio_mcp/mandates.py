import json
import re
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from typing import Literal, cast
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.order_history import OrderEventActor, OrderEventType
from portfolio_mcp.order_record_ops import _append_order_event
from portfolio_mcp.portfolio_risk import (
    MandateBudget,
    RiskLimits,
    breaker,
    buy_violation,
    tightest,
)
from portfolio_mcp.risk_state import (
    MARKET_TIME_ZONE,
    RiskLimitsError,
    account_snapshot,
    parse_bound,
    risk_limits,
)
from portfolio_mcp.schema import (
    MandateOrderRecord,
    OrderDraftRecord,
    OrderRecord,
    StrategyMandateRecord,
)
from portfolio_mcp.stored_orders import OrderDraft
from portfolio_mcp.strategy_revisions import latest_revision, revision_exists
from portfolio_mcp.tenancy import ScopedDatabase

MANDATE_ENVIRONMENTS = frozenset({"paper", "fixture"})
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_SYMBOL = re.compile(r"[A-Z][A-Z0-9.]{0,15}")
_MARKET_OPEN = time(9, 30)
_MARKET_CLOSE = time(16, 0)
MANDATE_REVISION_CHANGED = "mandate_revision_changed"


class MandateError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Mandate:
    id: str
    strategy_id: str
    strategy_revision: int | None
    account_id: str
    environment: str
    allowed_symbols: frozenset[str]
    max_position_weight: Decimal
    max_daily_notional_usd: Decimal
    max_daily_orders: int
    max_daily_loss_pct: Decimal
    max_drawdown_pct: Decimal
    market_hours_only: bool
    enabled: bool
    created_at: datetime
    updated_at: datetime
    version: int

    @property
    def limits(self) -> RiskLimits:
        return RiskLimits(
            self.max_position_weight, self.max_daily_loss_pct, self.max_drawdown_pct
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "strategy_id": self.strategy_id,
            "strategy_revision": self.strategy_revision,
            "account_id": self.account_id,
            "environment": self.environment,
            "allowed_symbols": sorted(self.allowed_symbols),
            "max_position_weight": str(self.max_position_weight),
            "max_daily_notional_usd": str(self.max_daily_notional_usd),
            "max_daily_orders": self.max_daily_orders,
            "max_daily_loss_pct": str(self.max_daily_loss_pct),
            "max_drawdown_pct": str(self.max_drawdown_pct),
            "market_hours_only": self.market_hours_only,
            "enabled": self.enabled,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "version": self.version,
        }


@dataclass(frozen=True)
class MandateTerms:
    allowed_symbols: list[str]
    max_position_weight: str
    max_daily_notional_usd: str
    max_daily_orders: int
    max_daily_loss_pct: str
    max_drawdown_pct: str
    market_hours_only: bool
    enabled: bool


def _mandate(record: StrategyMandateRecord) -> Mandate:
    return Mandate(
        id=record.id,
        strategy_id=record.strategy_id,
        strategy_revision=record.strategy_revision,
        account_id=record.account_id,
        environment=record.environment,
        allowed_symbols=frozenset(json.loads(record.allowed_symbols_json)),
        max_position_weight=record.max_position_weight,
        max_daily_notional_usd=record.max_daily_notional_usd,
        max_daily_orders=record.max_daily_orders,
        max_daily_loss_pct=record.max_daily_loss_pct,
        max_drawdown_pct=record.max_drawdown_pct,
        market_hours_only=record.market_hours_only,
        enabled=record.enabled,
        created_at=record.created_at,
        updated_at=record.updated_at,
        version=record.version,
    )


def _terms_values(terms: MandateTerms) -> dict[str, object]:
    symbols = sorted(set(terms.allowed_symbols))
    if not symbols or len(symbols) > 500 or len(symbols) != len(terms.allowed_symbols):
        raise MandateError(
            "validation_error", "allowed_symbols must list 1 to 500 distinct symbols"
        )
    if any(not _SYMBOL.fullmatch(symbol) for symbol in symbols):
        raise MandateError("validation_error", "allowed_symbols has an invalid symbol")
    if not 1 <= terms.max_daily_orders <= 10_000:
        raise MandateError(
            "validation_error", "max_daily_orders must be between 1 and 10000"
        )
    try:
        return {
            "allowed_symbols_json": json.dumps(symbols),
            "max_position_weight": parse_bound(
                terms.max_position_weight,
                "max_position_weight",
                upper=Decimal("1"),
                required=True,
            ),
            "max_daily_notional_usd": parse_bound(
                terms.max_daily_notional_usd,
                "max_daily_notional_usd",
                upper=Decimal("1000000000000"),
                required=True,
            ),
            "max_daily_orders": terms.max_daily_orders,
            "max_daily_loss_pct": parse_bound(
                terms.max_daily_loss_pct,
                "max_daily_loss_pct",
                upper=Decimal("100"),
                required=True,
            ),
            "max_drawdown_pct": parse_bound(
                terms.max_drawdown_pct,
                "max_drawdown_pct",
                upper=Decimal("100"),
                required=True,
            ),
            "market_hours_only": terms.market_hours_only,
            "enabled": terms.enabled,
        }
    except RiskLimitsError as error:
        raise MandateError("validation_error", str(error)) from error


def within_market_hours(now: datetime) -> bool:
    local = now.astimezone(MARKET_TIME_ZONE)
    return local.weekday() < 5 and _MARKET_OPEN <= local.time() < _MARKET_CLOSE


class MandateService:
    """Mandates are created and changed only through the owner-only API."""

    def __init__(self, database: ScopedDatabase) -> None:
        self._database = database
        self._connections = ConnectionStore(database)

    def list(self) -> list[Mandate]:
        with self._database.sessions() as session:
            records = session.scalars(
                select(StrategyMandateRecord).order_by(
                    StrategyMandateRecord.strategy_id, StrategyMandateRecord.account_id
                )
            )
            return [_mandate(record) for record in records]

    def get(self, mandate_id: str) -> Mandate | None:
        with self._database.sessions() as session:
            record = session.get(StrategyMandateRecord, mandate_id)
            return _mandate(record) if record is not None else None

    def _revision(self, strategy_id: str, revision: int | None) -> int | None:
        """The revision a mandate is pinned to: the named one, else the latest."""
        with self._database.sessions() as session:
            if revision is None:
                return latest_revision(session, strategy_id)
            if not revision_exists(session, strategy_id, revision):
                raise MandateError(
                    "validation_error", "strategy_revision does not exist"
                )
            return revision

    def create(
        self,
        strategy_id: str,
        account_id: str,
        terms: MandateTerms,
        strategy_revision: int | None = None,
    ) -> Mandate:
        if not _IDENTIFIER.fullmatch(strategy_id):
            raise MandateError("validation_error", "strategy_id is invalid")
        strategy_revision = self._revision(strategy_id, strategy_revision)
        values = _terms_values(terms)
        route = self._connections.account_route(account_id)
        if route is None or not route.active:
            raise MandateError("account_route_unavailable", "Account is not connected")
        if route.environment not in MANDATE_ENVIRONMENTS:
            raise MandateError(
                "mandate_environment_unsupported",
                "Mandates are limited to paper accounts",
            )
        now = self._database.now()
        record = StrategyMandateRecord(
            id=str(uuid4()),
            strategy_id=strategy_id,
            strategy_revision=strategy_revision,
            account_id=account_id,
            environment=route.environment,
            created_at=now,
            updated_at=now,
            version=1,
            **values,
        )
        try:
            with self._database.sessions.begin() as session:
                session.add(record)
        except IntegrityError as error:
            raise MandateError(
                "mandate_exists", "This strategy already has a mandate for the account"
            ) from error
        return _mandate(record)

    def update(
        self,
        mandate_id: str,
        terms: MandateTerms,
        version: int,
        strategy_revision: int | None = None,
    ) -> Mandate:
        """Changes the terms; naming a strategy_revision re-pins the mandate."""
        values = _terms_values(terms)
        if strategy_revision is not None:
            current = self.get(mandate_id)
            if current is None:
                raise MandateError("mandate_not_found", "Mandate not found")
            values["strategy_revision"] = self._revision(
                current.strategy_id, strategy_revision
            )
        with self._database.sessions.begin() as session:
            updated = cast(
                CursorResult[object],
                session.execute(
                    update(StrategyMandateRecord)
                    .where(
                        StrategyMandateRecord.id == mandate_id,
                        StrategyMandateRecord.version == version,
                    )
                    .values(
                        **values, updated_at=self._database.now(), version=version + 1
                    )
                ),
            )
            record = session.get(StrategyMandateRecord, mandate_id)
            if record is None:
                raise MandateError("mandate_not_found", "Mandate not found")
            if updated.rowcount != 1:
                raise MandateError(
                    "mandate_conflict", "Mandate changed; reload and try again"
                )
            session.refresh(record)
            return _mandate(record)

    def budget(self, mandate: Mandate, now: datetime) -> MandateBudget:
        with self._database.sessions() as session:
            orders, notional = self._usage(session, mandate.id, now)
        return MandateBudget(
            mandate.allowed_symbols,
            mandate.max_daily_notional_usd - notional,
            mandate.max_daily_orders - orders,
        )

    def effective_limits(self, mandate: Mandate) -> RiskLimits:
        return tightest(risk_limits(self._database)[0], mandate.limits)

    def authorize(
        self,
        draft: OrderDraft,
        mandate_id: str,
        run_id: str,
        now: datetime,
        external_buys: Decimal = Decimal("0"),
        run_revision: int | None | Literal["any"] = "any",
    ) -> None:
        """Reserve this draft against the mandate's daily budget, or refuse.

        run_revision is the strategy revision the mandate was pinned to when the
        run producing this draft began; a mandate re-pinned since is refused.
        """
        if not _IDENTIFIER.fullmatch(run_id):
            raise MandateError("validation_error", "run_id is invalid")
        notional = draft.estimated_notional
        if notional is None or not notional.is_finite() or notional <= 0:
            raise MandateError("quote_unavailable", "The order has no price estimate")
        route = self._connections.account_route(draft.account_id)
        authorization_id = str(uuid4())
        with self._database.sessions.begin() as session:
            locked = cast(
                CursorResult[object],
                session.execute(
                    update(StrategyMandateRecord)
                    .where(StrategyMandateRecord.account_id == draft.account_id)
                    .values(version=StrategyMandateRecord.version)
                ),
            )
            record = session.get(StrategyMandateRecord, mandate_id)
            if locked.rowcount < 1 or record is None:
                raise MandateError("mandate_not_found", "Mandate not found")
            mandate = _mandate(record)
            if not mandate.enabled:
                raise MandateError("mandate_disabled", "The mandate is disabled")
            if run_revision != "any" and mandate.strategy_revision != run_revision:
                raise MandateError(
                    MANDATE_REVISION_CHANGED,
                    "The mandate is pinned to another strategy revision",
                )
            if draft.account_id != mandate.account_id:
                raise MandateError(
                    "mandate_account_mismatch", "The mandate covers another account"
                )
            if (
                route is None
                or route.environment != mandate.environment
                or route.environment not in MANDATE_ENVIRONMENTS
            ):
                raise MandateError(
                    "mandate_environment_mismatch",
                    "The account is not in the mandate's environment",
                )
            if draft.symbol not in mandate.allowed_symbols:
                raise MandateError(
                    "mandate_symbol_not_allowed", "The mandate excludes this symbol"
                )
            if mandate.market_hours_only and not within_market_hours(now):
                raise MandateError(
                    "mandate_outside_market_hours",
                    "The mandate only trades in regular market hours",
                )
            limits = self.effective_limits(mandate)
            snapshot = account_snapshot(self._database, draft.account_id, now)
            if snapshot is None:
                raise MandateError(
                    "risk_state_unavailable", "Current account risk state is unknown"
                )
            violation = (
                buy_violation(
                    snapshot,
                    limits,
                    draft.symbol,
                    notional + external_buys + self._reserved_buys(session, draft, now),
                )
                if draft.side == "buy"
                else breaker(snapshot, limits)
            )
            if violation is not None:
                raise MandateError(violation, "A hard risk limit blocks this order")
            orders, used = self._usage(session, mandate.id, now)
            if orders >= mandate.max_daily_orders:
                raise MandateError(
                    "mandate_daily_orders_exceeded",
                    "The mandate's daily order count is used up",
                )
            if used + notional > mandate.max_daily_notional_usd:
                raise MandateError(
                    "mandate_daily_notional_exceeded",
                    "The mandate's daily notional is used up",
                )
            session.add(
                MandateOrderRecord(
                    id=authorization_id,
                    draft_id=draft.id,
                    mandate_id=mandate.id,
                    mandate_version=mandate.version,
                    run_id=run_id,
                    symbol=draft.symbol,
                    side=draft.side,
                    notional_usd=notional,
                    trading_date=now.astimezone(MARKET_TIME_ZONE).date(),
                    created_at=now,
                )
            )
            _append_order_event(
                session,
                draft_id=draft.id,
                order_id=None,
                account_id=draft.account_id,
                event_type=OrderEventType.AUTHORIZATION_CONSUMED,
                actor=OrderEventActor.STRATEGY,
                occurred_at=now,
                details={
                    "authorization_id": authorization_id,
                    "action": "submit",
                    "mandate_id": mandate.id,
                    "mandate_version": mandate.version,
                    "run_id": run_id,
                },
                deduplication_key=f"authorization:{authorization_id}:consumed",
            )

    def _reserved_buys(self, session, draft: OrderDraft, now: datetime) -> Decimal:
        """Mandate buys on this account and symbol that may still become orders."""
        rows = session.scalars(
            select(MandateOrderRecord.notional_usd)
            .join(
                StrategyMandateRecord,
                StrategyMandateRecord.id == MandateOrderRecord.mandate_id,
            )
            .join(OrderDraftRecord, OrderDraftRecord.id == MandateOrderRecord.draft_id)
            .where(
                StrategyMandateRecord.account_id == draft.account_id,
                OrderDraftRecord.expires_at >= now,
                MandateOrderRecord.symbol == draft.symbol,
                MandateOrderRecord.side == "buy",
                MandateOrderRecord.draft_id != draft.id,
                MandateOrderRecord.draft_id.not_in(select(OrderRecord.draft_id)),
            )
        ).all()
        return sum(rows, start=Decimal("0"))

    def _usage(self, session, mandate_id: str, now: datetime) -> tuple[int, Decimal]:
        rows = session.scalars(
            select(MandateOrderRecord.notional_usd).where(
                MandateOrderRecord.mandate_id == mandate_id,
                MandateOrderRecord.trading_date
                == now.astimezone(MARKET_TIME_ZONE).date(),
            )
        ).all()
        return len(rows), sum(rows, start=Decimal("0"))
