from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal
from typing import Protocol

from portfolio_mcp.price_store import DailyBar

TRADING_DAYS = Decimal(252)
BPS = Decimal(10_000)
SHARE_STEP = Decimal("0.000001")
RATIO_STEP = Decimal("0.000001")
CENT = Decimal("0.01")


class BacktestError(ValueError):
    pass


class LookAheadError(BacktestError):
    pass


@dataclass(frozen=True)
class Costs:
    fee_bps: Decimal = Decimal(1)
    slippage_bps: Decimal = Decimal(5)

    def __post_init__(self) -> None:
        if self.fee_bps < 0 or self.slippage_bps < 0:
            raise BacktestError("Fee and slippage must not be negative")


class MarketView:
    """Bars a strategy may see when deciding after the close of `as_of`."""

    def __init__(
        self,
        bars: Mapping[str, Sequence[DailyBar]],
        visible: int,
        opening: bool = False,
    ) -> None:
        self._bars = bars
        self._visible = visible
        # True until the run has taken its first position, so a strategy that
        # holds between signals still opens on its first decision.
        self.opening = opening
        self.symbols = tuple(bars)
        self.as_of = next(iter(bars.values()))[visible - 1].bar_date

    def history(self, symbol: str, end: date | None = None) -> Sequence[DailyBar]:
        self._check(end)
        visible = self._series(symbol)[: self._visible]
        if end is None:
            return visible
        return [bar for bar in visible if bar.bar_date <= end]

    def bar(self, symbol: str, day: date) -> DailyBar:
        self._check(day)
        for bar in reversed(self._series(symbol)[: self._visible]):
            if bar.bar_date == day:
                return bar
        raise BacktestError(f"No {symbol} bar on {day}")

    def latest(self, symbol: str) -> DailyBar:
        return self._series(symbol)[self._visible - 1]

    def _series(self, symbol: str) -> Sequence[DailyBar]:
        if symbol not in self._bars:
            raise BacktestError(f"{symbol} is not loaded for this backtest")
        return self._bars[symbol]

    def _check(self, day: date | None) -> None:
        if day is not None and day > self.as_of:
            raise LookAheadError(
                f"Strategy asked for {day} while deciding on {self.as_of}"
            )


class Strategy(Protocol):
    name: str

    @property
    def params(self) -> Mapping[str, str]: ...

    @property
    def symbols(self) -> Sequence[str]: ...

    def target_weights(self, view: MarketView) -> Mapping[str, Decimal] | None:
        """Target weights after today's close; None keeps current holdings."""
        ...


@dataclass(frozen=True)
class Trade:
    day: date
    symbol: str
    side: str
    quantity: Decimal
    price: Decimal
    fee: Decimal


@dataclass(frozen=True)
class Metrics:
    final_equity: Decimal
    total_return: Decimal
    annual_return: Decimal
    max_drawdown: Decimal
    sharpe: Decimal | None
    turnover: Decimal


@dataclass(frozen=True)
class Simulation:
    curve: tuple[tuple[date, Decimal], ...]
    trades: tuple[Trade, ...]
    metrics: Metrics
    # What the strategy asked for after each close, keyed by that session.
    decisions: tuple[tuple[date, Mapping[str, Decimal] | None], ...] = ()


def decide(
    strategy: Strategy,
    bars: Mapping[str, Sequence[DailyBar]],
    visible: int,
    *,
    opening: bool = False,
) -> Mapping[str, Decimal] | None:
    """The one place a strategy is asked for targets, in backtests and on paper."""
    weights = strategy.target_weights(MarketView(bars, visible, opening))
    if weights is None:
        return None
    for symbol, weight in weights.items():
        if symbol not in bars:
            raise BacktestError(f"Strategy targeted unloaded symbol {symbol}")
        if not isinstance(weight, Decimal) or not weight.is_finite() or weight < 0:
            raise BacktestError(f"Weight for {symbol} must be a non-negative Decimal")
    missing = sorted(set(strategy.symbols) - set(weights))
    if missing:
        raise BacktestError(
            f"Target weights must name every symbol the strategy trades; "
            f"use 0 to exit {', '.join(missing)}"
        )
    if sum(weights.values(), Decimal(0)) > 1:
        raise BacktestError("Target weights must not exceed 1 in total")
    return dict(weights)


def simulate(
    strategy: Strategy,
    bars: Mapping[str, Sequence[DailyBar]],
    initial_cash: Decimal = Decimal(100_000),
    costs: Costs = Costs(),
    *,
    start: date | None = None,
) -> Simulation:
    """Replay one day at a time: decide after each close, fill at the next open.

    Bars before `start` are warm-up history: visible to the strategy, never traded.
    """
    calendar = _calendar(bars)
    first = next(
        (i for i, day in enumerate(calendar) if start is None or day >= start),
        len(calendar),
    )
    if len(calendar) - first < 3:
        raise BacktestError("A backtest needs at least three sessions")
    if initial_cash <= 0:
        raise BacktestError("Initial cash must be positive")
    cash = initial_cash
    shares: dict[str, Decimal] = {}
    pending: Mapping[str, Decimal] | None = None
    opening = True
    curve: list[tuple[date, Decimal]] = []
    trades: list[Trade] = []
    decisions: list[tuple[date, Mapping[str, Decimal] | None]] = []
    for index in range(first, len(calendar)):
        day = calendar[index]
        if pending is not None:
            opens = {symbol: _adjusted_open(bars[symbol][index]) for symbol in bars}
            cash, filled = _rebalance(day, pending, shares, cash, opens, costs)
            trades.extend(filled)
        equity = cash + sum(
            (quantity * bars[symbol][index].adjusted_close)
            for symbol, quantity in shares.items()
        )
        curve.append((day, equity))
        if index + 1 < len(calendar):
            pending = decide(strategy, bars, index + 1, opening=opening)
            opening = opening and pending is None
            decisions.append((day, pending))
    return Simulation(
        tuple(curve), tuple(trades), _metrics(curve, trades), tuple(decisions)
    )


def _calendar(bars: Mapping[str, Sequence[DailyBar]]) -> list[date]:
    if not bars:
        raise BacktestError("A backtest needs at least one symbol")
    for symbol, series in bars.items():
        if not series:
            raise BacktestError(f"No stored bars for {symbol} in the window")
    calendars = {
        symbol: [bar.bar_date for bar in series] for symbol, series in bars.items()
    }
    calendar = next(iter(calendars.values()))
    if calendar != sorted(set(calendar)):
        raise BacktestError("Bars must be in date order without duplicates")
    for symbol, days in calendars.items():
        if days != calendar:
            raise BacktestError(f"{symbol} does not have a bar for every session")
    for symbol, series in bars.items():
        if any(min(bar.open, bar.close, bar.adjusted_close) <= 0 for bar in series):
            raise BacktestError(f"{symbol} has a non-positive price")
    return calendar


def _adjusted_open(bar: DailyBar) -> Decimal:
    return bar.open * bar.adjusted_close / bar.close


def _rebalance(
    day: date,
    targets: Mapping[str, Decimal],
    shares: dict[str, Decimal],
    cash: Decimal,
    opens: Mapping[str, Decimal],
    costs: Costs,
) -> tuple[Decimal, list[Trade]]:
    fee_rate = costs.fee_bps / BPS
    slippage = costs.slippage_bps / BPS
    equity = cash + sum(quantity * opens[symbol] for symbol, quantity in shares.items())
    trades: list[Trade] = []
    buys: dict[str, Decimal] = {}
    # Like the paper planner, only named symbols trade; an exit is a zero weight.
    for symbol in sorted(targets):
        held = shares.get(symbol, Decimal(0))
        weight = targets[symbol]
        change = weight * equity / opens[symbol] - held
        if change > 0:
            buys[symbol] = change
            continue
        quantity = held if weight == 0 else _whole_step(min(held, -change))
        if quantity == 0:
            continue
        price = opens[symbol] * (1 - slippage)
        fee = quantity * price * fee_rate
        cash += quantity * price - fee
        shares[symbol] = held - quantity
        if shares[symbol] == 0:
            del shares[symbol]
        trades.append(Trade(day, symbol, "sell", quantity, price, fee))
    cost = sum(
        quantity * opens[symbol] * (1 + slippage) * (1 + fee_rate)
        for symbol, quantity in buys.items()
    )
    scale = min(Decimal(1), cash / cost) if cost else Decimal(1)
    for symbol, wanted in buys.items():
        quantity = _whole_step(wanted * scale)
        if quantity == 0:
            continue
        price = opens[symbol] * (1 + slippage)
        fee = quantity * price * fee_rate
        cash -= quantity * price + fee
        shares[symbol] = shares.get(symbol, Decimal(0)) + quantity
        trades.append(Trade(day, symbol, "buy", quantity, price, fee))
    return cash, trades


def _whole_step(quantity: Decimal) -> Decimal:
    return quantity.quantize(SHARE_STEP, rounding=ROUND_DOWN)


def _metrics(curve: Sequence[tuple[date, Decimal]], trades: Sequence[Trade]) -> Metrics:
    values = [equity for _, equity in curve]
    returns = [after / before - 1 for before, after in zip(values, values[1:])]
    periods = Decimal(len(returns))
    growth = values[-1] / values[0]
    peak = values[0]
    drawdown = Decimal(0)
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    mean = sum(returns, Decimal(0)) / periods
    variance = sum(((r - mean) ** 2 for r in returns), Decimal(0)) / (periods - 1)
    sharpe = (
        (mean / variance.sqrt() * TRADING_DAYS.sqrt()).quantize(RATIO_STEP)
        if variance > 0
        else None
    )
    traded = sum((trade.quantity * trade.price for trade in trades), Decimal(0))
    average_equity = sum(values, Decimal(0)) / len(values)
    return Metrics(
        final_equity=values[-1].quantize(CENT),
        total_return=(growth - 1).quantize(RATIO_STEP),
        annual_return=(growth ** (TRADING_DAYS / periods) - 1).quantize(RATIO_STEP),
        max_drawdown=drawdown.quantize(RATIO_STEP),
        sharpe=sharpe,
        turnover=(traded / average_equity * TRADING_DAYS / periods).quantize(
            RATIO_STEP
        ),
    )
