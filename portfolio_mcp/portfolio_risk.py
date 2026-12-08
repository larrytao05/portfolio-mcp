from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

DAILY_LOSS_LIMIT_REACHED = "daily_loss_limit_reached"
DRAWDOWN_LIMIT_REACHED = "drawdown_limit_reached"
POSITION_CAP_EXCEEDED = "position_cap_exceeded"
RISK_STATE_UNAVAILABLE = "risk_state_unavailable"

_HUNDRED = Decimal("100")
_ZERO = Decimal("0")


@dataclass(frozen=True)
class RiskLimits:
    """Weight is a fraction of equity in (0, 1]; the loss limits are percent."""

    max_position_weight: Decimal | None = None
    max_daily_loss_pct: Decimal | None = None
    max_drawdown_pct: Decimal | None = None

    @property
    def configured(self) -> bool:
        return any(
            value is not None
            for value in (
                self.max_position_weight,
                self.max_daily_loss_pct,
                self.max_drawdown_pct,
            )
        )


def tightest(*limits: RiskLimits) -> RiskLimits:
    def lowest(values: list[Decimal | None]) -> Decimal | None:
        present = [value for value in values if value is not None]
        return min(present) if present else None

    return RiskLimits(
        lowest([limit.max_position_weight for limit in limits]),
        lowest([limit.max_daily_loss_pct for limit in limits]),
        lowest([limit.max_drawdown_pct for limit in limits]),
    )


@dataclass(frozen=True)
class PortfolioSnapshot:
    equity: Decimal
    day_start_equity: Decimal | None
    peak_equity: Decimal
    holdings: Mapping[str, Decimal]
    prices: Mapping[str, Decimal]
    committed_buys: Mapping[str, Decimal]
    pending_sells: Mapping[str, Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class MandateBudget:
    allowed_symbols: frozenset[str] | None = None
    remaining_notional: Decimal | None = None
    remaining_orders: int | None = None


@dataclass(frozen=True)
class PlannedOrder:
    symbol: str
    side: str
    quantity: Decimal
    price: Decimal

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price


@dataclass(frozen=True)
class RiskPlan:
    orders: tuple[PlannedOrder, ...]
    breaker: str | None
    skipped: tuple[tuple[str, str], ...]


def _positive(value: Decimal | None) -> bool:
    return value is not None and value.is_finite() and value > 0


def breaker(snapshot: PortfolioSnapshot, limits: RiskLimits) -> str | None:
    """The tripped breaker, or None. Unknown or malformed equity trips it."""
    if limits.max_daily_loss_pct is None and limits.max_drawdown_pct is None:
        return None
    if not _positive(snapshot.equity) or not _positive(snapshot.peak_equity):
        return RISK_STATE_UNAVAILABLE
    if limits.max_daily_loss_pct is not None:
        day_start = snapshot.day_start_equity
        if day_start is None or not _positive(day_start):
            return RISK_STATE_UNAVAILABLE
        loss = day_start - snapshot.equity
        if loss * _HUNDRED >= limits.max_daily_loss_pct * day_start:
            return DAILY_LOSS_LIMIT_REACHED
    if limits.max_drawdown_pct is not None:
        drawdown = snapshot.peak_equity - snapshot.equity
        if drawdown * _HUNDRED >= limits.max_drawdown_pct * snapshot.peak_equity:
            return DRAWDOWN_LIMIT_REACHED
    return None


def buy_violation(
    snapshot: PortfolioSnapshot,
    limits: RiskLimits,
    symbol: str,
    notional: Decimal,
) -> str | None:
    """Why a buy of `notional` in `symbol` breaks the hard limits, or None."""
    tripped = breaker(snapshot, limits)
    if tripped is not None:
        return tripped
    if limits.max_position_weight is None:
        return None
    if not _positive(snapshot.equity) or not notional.is_finite() or notional < 0:
        return RISK_STATE_UNAVAILABLE
    exposure = _exposure(snapshot, symbol)
    if exposure is None:
        return RISK_STATE_UNAVAILABLE
    if exposure + notional > limits.max_position_weight * snapshot.equity:
        return POSITION_CAP_EXCEEDED
    return None


def _exposure(snapshot: PortfolioSnapshot, symbol: str) -> Decimal | None:
    held = snapshot.holdings.get(symbol, _ZERO)
    committed = snapshot.committed_buys.get(symbol, _ZERO)
    if not held.is_finite() or not committed.is_finite() or committed < 0:
        return None
    if held == 0:
        return committed
    price = snapshot.prices.get(symbol)
    if not _positive(price):
        return None
    assert price is not None
    return max(held, _ZERO) * price + committed


def plan_orders(
    snapshot: PortfolioSnapshot,
    target_weights: Mapping[str, Decimal],
    limits: RiskLimits,
    budget: MandateBudget | None = None,
) -> RiskPlan:
    """Turn target weights into whole-share orders that respect every bound.

    Sells come first, then buys, each in symbol order, so the result depends
    only on the inputs.
    """
    budget = budget or MandateBudget()
    if (
        any(not weight.is_finite() or weight < 0 for weight in target_weights.values())
        or sum(target_weights.values(), start=_ZERO) > 1
    ):
        raise ValueError("Target weights must be non-negative and sum to at most 1")
    if not _positive(snapshot.equity):
        return RiskPlan((), RISK_STATE_UNAVAILABLE, ())
    tripped = breaker(snapshot, limits)
    if tripped is not None:
        return RiskPlan((), tripped, ())

    skipped: list[tuple[str, str]] = []
    sells: list[PlannedOrder] = []
    buys: list[PlannedOrder] = []
    for symbol in sorted(target_weights):
        if budget.allowed_symbols is not None and symbol not in budget.allowed_symbols:
            skipped.append((symbol, "symbol_not_allowed"))
            continue
        price = snapshot.prices.get(symbol)
        exposure = _exposure(snapshot, symbol)
        if not _positive(price) or exposure is None:
            skipped.append((symbol, "price_unavailable"))
            continue
        assert price is not None
        weight = target_weights[symbol]
        if limits.max_position_weight is not None:
            weight = min(weight, limits.max_position_weight)
        target_value = weight * snapshot.equity
        pending = snapshot.pending_sells.get(symbol, _ZERO)
        if not pending.is_finite() or pending < 0:
            skipped.append((symbol, "price_unavailable"))
            continue
        held = max(snapshot.holdings.get(symbol, _ZERO) - pending, _ZERO)
        if exposure < target_value:
            quantity = ((target_value - exposure) / price).to_integral_value(
                ROUND_FLOOR
            )
            if quantity > 0:
                buys.append(PlannedOrder(symbol, "buy", quantity, price))
        elif held * price > target_value:
            quantity = min(
                ((held * price - target_value) / price).to_integral_value(
                    ROUND_CEILING
                ),
                held.to_integral_value(ROUND_FLOOR),
            )
            if quantity > 0:
                sells.append(PlannedOrder(symbol, "sell", quantity, price))

    orders: list[PlannedOrder] = []
    remaining_notional = budget.remaining_notional
    remaining_orders = budget.remaining_orders
    for order in (*sells, *buys):
        if remaining_orders is not None and remaining_orders <= 0:
            skipped.append((order.symbol, "mandate_daily_orders_exceeded"))
            continue
        if remaining_notional is not None:
            affordable = (
                max(remaining_notional, _ZERO) / order.price
            ).to_integral_value(ROUND_FLOOR)
            if affordable < order.quantity:
                order = PlannedOrder(order.symbol, order.side, affordable, order.price)
            if order.quantity <= 0:
                skipped.append((order.symbol, "mandate_daily_notional_exceeded"))
                continue
            remaining_notional -= order.notional
        if remaining_orders is not None:
            remaining_orders -= 1
        orders.append(order)
    return RiskPlan(tuple(orders), None, tuple(skipped))
