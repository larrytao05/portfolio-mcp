from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, update
from sqlalchemy.engine import CursorResult

from portfolio_mcp.execution import OrderState
from portfolio_mcp.portfolio_risk import PortfolioSnapshot, RiskLimits
from portfolio_mcp.schema import (
    AccountRecord,
    DailyAccountValueRecord,
    OrderDraftRecord,
    OrderRecord,
    PositionRecord,
    RiskLimitsRecord,
)
from portfolio_mcp.schema_dialect import upsert_insert
from portfolio_mcp.tenancy import ScopedDatabase

MARKET_TIME_ZONE = ZoneInfo("America/New_York")
_OPEN_STATES = (
    OrderState.SUBMITTING,
    OrderState.ACCEPTED,
    OrderState.PARTIALLY_FILLED,
    OrderState.CANCEL_PENDING,
    OrderState.UNKNOWN,
)
_MAX_BALANCE_AGE = timedelta(days=1)
_DEAD_STATES = (OrderState.REJECTED, OrderState.CANCELED, OrderState.EXPIRED)


class RiskLimitsError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def parse_bound(
    value: str | None, field: str, *, upper: Decimal, required: bool = False
) -> Decimal | None:
    if value is None:
        if required:
            raise RiskLimitsError("validation_error", f"{field} is required")
        return None
    try:
        parsed = Decimal(value)
    except (ArithmeticError, ValueError) as error:
        raise RiskLimitsError("validation_error", f"{field} must be numeric") from error
    exponent = parsed.as_tuple().exponent
    if (
        not parsed.is_finite()
        or parsed <= 0
        or parsed > upper
        or not isinstance(exponent, int)
        or -exponent > 8
    ):
        raise RiskLimitsError(
            "validation_error", f"{field} must be greater than 0 and at most {upper}"
        )
    return parsed


def risk_limits(db: ScopedDatabase) -> tuple[RiskLimits, int, datetime | None]:
    with db.sessions() as session:
        record = session.get(RiskLimitsRecord, db.user_id)
        if record is None:
            return RiskLimits(), 0, None
        return (
            RiskLimits(
                record.max_position_weight,
                record.max_daily_loss_pct,
                record.max_drawdown_pct,
            ),
            record.version,
            record.updated_at,
        )


def replace_risk_limits(
    db: ScopedDatabase,
    *,
    max_position_weight: str | None,
    max_daily_loss_pct: str | None,
    max_drawdown_pct: str | None,
    version: int,
) -> None:
    values = {
        "max_position_weight": parse_bound(
            max_position_weight, "max_position_weight", upper=Decimal("1")
        ),
        "max_daily_loss_pct": parse_bound(
            max_daily_loss_pct, "max_daily_loss_pct", upper=Decimal("100")
        ),
        "max_drawdown_pct": parse_bound(
            max_drawdown_pct, "max_drawdown_pct", upper=Decimal("100")
        ),
        "updated_at": db.now(),
        "version": version + 1,
    }
    with db.sessions.begin() as session:
        if version == 0:
            inserted = cast(
                CursorResult[object],
                session.execute(
                    upsert_insert(session, RiskLimitsRecord)
                    .values(user_id=db.user_id, **values)
                    .on_conflict_do_nothing(index_elements=("user_id",))
                ),
            )
            if inserted.rowcount == 1:
                return
        updated = cast(
            CursorResult[object],
            session.execute(
                update(RiskLimitsRecord)
                .where(
                    RiskLimitsRecord.user_id == db.user_id,
                    RiskLimitsRecord.version == version,
                )
                .values(**values)
            ),
        )
        if updated.rowcount != 1:
            raise RiskLimitsError(
                "risk_limits_conflict", "Risk limits changed; reload and try again"
            )


def risk_limits_dict(db: ScopedDatabase) -> dict[str, object]:
    limits, version, updated_at = risk_limits(db)

    def text(value: Decimal | None) -> str | None:
        return str(value) if value is not None else None

    return {
        "max_position_weight": text(limits.max_position_weight),
        "max_daily_loss_pct": text(limits.max_daily_loss_pct),
        "max_drawdown_pct": text(limits.max_drawdown_pct),
        "updated_at": updated_at.isoformat() if updated_at else None,
        "version": version,
    }


def account_snapshot(
    db: ScopedDatabase,
    account_id: str,
    now: datetime,
    exclude_draft_id: str | None = None,
) -> PortfolioSnapshot | None:
    """Saved equity, holdings and orders not yet in them; None when unknown or stale."""
    today = now.astimezone(MARKET_TIME_ZONE).date()
    with db.sessions() as session:
        account = session.get(AccountRecord, account_id)
        if (
            account is None
            or account.is_stale
            or account.refreshed_at < now - _MAX_BALANCE_AGE
        ):
            return None
        positions = list(
            session.scalars(
                select(PositionRecord).where(PositionRecord.account_id == account_id)
            )
        )
        if not positions or any(
            position.market_value is None
            or not position.market_value.is_finite()
            or not position.quantity.is_finite()
            or position.currency != account.currency
            for position in positions
        ):
            return None
        equity = sum(
            (position.market_value or Decimal("0") for position in positions),
            start=Decimal("0"),
        )
        holdings: dict[str, Decimal] = {}
        prices: dict[str, Decimal] = {}
        for position in positions:
            holdings[position.symbol] = position.quantity
            if position.quantity > 0 and position.market_value is not None:
                prices[position.symbol] = position.market_value / position.quantity
        values = list(
            session.scalars(
                select(DailyAccountValueRecord)
                .where(DailyAccountValueRecord.account_id == account_id)
                .order_by(DailyAccountValueRecord.snapshot_date)
            )
        )
        earlier = [value.value for value in values if value.snapshot_date < today]
        day_start = earlier[-1] if earlier else None
        peak = max([equity, *(value.value for value in values)])
        committed: dict[str, Decimal] = {}
        pending_sells: dict[str, Decimal] = {}
        recent = session.execute(
            select(OrderRecord, OrderDraftRecord.estimated_notional)
            .join(OrderDraftRecord, OrderDraftRecord.id == OrderRecord.draft_id)
            .where(
                OrderRecord.account_id == account_id,
                or_(
                    OrderRecord.state.in_(_OPEN_STATES),
                    OrderRecord.updated_at >= account.refreshed_at,
                ),
            )
        )
        for order, estimated_notional in recent:
            if order.draft_id == exclude_draft_id:
                continue
            quantity = order.quantity
            if order.state in _DEAD_STATES:
                quantity = order.filled_quantity or Decimal("0")
            if not quantity.is_finite() or quantity < 0:
                return None
            if quantity == 0:
                continue
            if order.side == "sell":
                pending_sells[order.symbol] = (
                    pending_sells.get(order.symbol, Decimal("0")) + quantity
                )
                continue
            if estimated_notional is None or order.quantity <= 0:
                return None
            committed[order.symbol] = (
                committed.get(order.symbol, Decimal("0"))
                + estimated_notional * quantity / order.quantity
            )
    return PortfolioSnapshot(
        equity, day_start, peak, holdings, prices, committed, pending_sells
    )


def own_order_ids(db: ScopedDatabase, account_id: str) -> set[str]:
    """Broker and client order ids of every order this app placed on the account."""
    with db.sessions() as session:
        rows = session.execute(
            select(OrderRecord.broker_order_id, OrderRecord.client_order_id).where(
                OrderRecord.account_id == account_id
            )
        )
        return {value for row in rows for value in row if value}
