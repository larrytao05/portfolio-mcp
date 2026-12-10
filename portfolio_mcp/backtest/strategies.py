from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from portfolio_mcp.backtest.engine import BacktestError, MarketView, Strategy
from portfolio_mcp.price_store import UNIVERSE


@dataclass(frozen=True)
class ParamSpec:
    """One bounded setting of a shipped strategy, as the backtest form shows it."""

    name: str
    label: str
    kind: str  # "symbol", "symbols" or "integer"
    default: str
    help: str
    minimum: int | None = None
    maximum: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.kind,
            "default": self.default,
            "help": self.help,
            "minimum": self.minimum,
            "maximum": self.maximum,
        }


@dataclass(frozen=True)
class BuyAndHold:
    symbol: str = "SPY"
    name = "buy_and_hold"
    description = "Buys one symbol with all the cash on the first day and never sells."
    param_specs = (
        ParamSpec("symbol", "Symbol", "symbol", "SPY", "One symbol from the universe."),
    )

    @property
    def params(self) -> Mapping[str, str]:
        return {"symbol": self.symbol}

    @property
    def symbols(self) -> Sequence[str]:
        return (self.symbol,)

    def target_weights(self, view: MarketView) -> Mapping[str, Decimal] | None:
        return {self.symbol: Decimal(1)}


MIN_LOOKBACK_DAYS, MAX_LOOKBACK_DAYS = 20, 250
MAX_TREND_SYMBOLS = 10


@dataclass(frozen=True)
class MovingAverageTrend:
    """Hold each symbol only while it closes above its own moving average."""

    symbols_csv: str = "SPY,QQQ,EFA,TLT,GLD"
    lookback_days: str = "200"
    name = "moving_average_trend"
    description = (
        "Each symbol whose adjusted close is above its own simple moving average "
        "gets an equal share of the portfolio (1 / number of symbols). A symbol "
        "at or below its average, or without enough history to compute it, gets "
        "0 and its share stays in cash. It trades at the next open after a run's "
        "first decision, after a symbol crosses its average and after the first "
        "close of each month, and holds otherwise."
    )
    param_specs = (
        ParamSpec(
            "symbols_csv",
            "Symbols",
            "symbols",
            "SPY,QQQ,EFA,TLT,GLD",
            f"1 to {MAX_TREND_SYMBOLS} symbols from the universe, comma separated.",
            1,
            MAX_TREND_SYMBOLS,
        ),
        ParamSpec(
            "lookback_days",
            "Moving average days",
            "integer",
            "200",
            "Sessions in the moving average, counting the latest close.",
            MIN_LOOKBACK_DAYS,
            MAX_LOOKBACK_DAYS,
        ),
    )

    def __post_init__(self) -> None:
        symbols = self.symbols
        if not 1 <= len(symbols) <= MAX_TREND_SYMBOLS:
            raise BacktestError(f"Choose 1 to {MAX_TREND_SYMBOLS} symbols")
        if len(set(symbols)) != len(symbols):
            raise BacktestError("Symbols must not repeat")
        unknown = [symbol for symbol in symbols if symbol not in UNIVERSE]
        if unknown:
            raise BacktestError(f"Not in the universe: {', '.join(unknown)}")
        if not (
            isinstance(self.lookback_days, str)
            and self.lookback_days.isascii()
            and self.lookback_days.isdigit()
            and MIN_LOOKBACK_DAYS <= int(self.lookback_days) <= MAX_LOOKBACK_DAYS
        ):
            raise BacktestError(
                "Moving average days must be a whole number from "
                f"{MIN_LOOKBACK_DAYS} to {MAX_LOOKBACK_DAYS}"
            )

    @property
    def params(self) -> Mapping[str, str]:
        return {
            "symbols_csv": ",".join(self.symbols),
            "lookback_days": str(int(self.lookback_days)),
        }

    @property
    def symbols(self) -> Sequence[str]:
        if not isinstance(self.symbols_csv, str):
            raise BacktestError("Symbols must be a comma separated list")
        return tuple(
            part.strip().upper() for part in self.symbols_csv.split(",") if part.strip()
        )

    def target_weights(self, view: MarketView) -> Mapping[str, Decimal] | None:
        symbols = self.symbols
        lookback = int(self.lookback_days)
        closes = {
            symbol: [bar.adjusted_close for bar in view.history(symbol)]
            for symbol in symbols
        }
        today = [_in_trend(closes[symbol], lookback) for symbol in symbols]
        yesterday = [_in_trend(closes[symbol][:-1], lookback) for symbol in symbols]
        days = [bar.bar_date for bar in view.history(symbols[0])[-2:]]
        new_month = len(days) < 2 or days[0].month != days[1].month
        if today == yesterday and not new_month and not view.opening:
            return None
        share = Decimal(1) / len(symbols)
        return {
            symbol: share if held else Decimal(0)
            for symbol, held in zip(symbols, today, strict=True)
        }


def _in_trend(closes: Sequence[Decimal], lookback: int) -> bool:
    window = closes[-lookback:]
    return len(window) == lookback and window[-1] > sum(window, Decimal(0)) / lookback


STRATEGIES: Mapping[str, Callable[..., Strategy]] = {
    BuyAndHold.name: BuyAndHold,
    MovingAverageTrend.name: MovingAverageTrend,
}
