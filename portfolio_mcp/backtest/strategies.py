from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from portfolio_mcp.backtest.engine import MarketView, Strategy


@dataclass(frozen=True)
class BuyAndHold:
    symbol: str = "SPY"
    name = "buy_and_hold"

    @property
    def params(self) -> Mapping[str, str]:
        return {"symbol": self.symbol}

    @property
    def symbols(self) -> Sequence[str]:
        return (self.symbol,)

    def target_weights(self, view: MarketView) -> Mapping[str, Decimal] | None:
        if len(view.history(self.symbol)) > 1:
            return None
        return {self.symbol: Decimal(1)}


STRATEGIES: Mapping[str, Callable[..., Strategy]] = {BuyAndHold.name: BuyAndHold}
