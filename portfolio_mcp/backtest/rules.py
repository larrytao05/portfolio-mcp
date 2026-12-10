"""Authored strategies: a fixed menu of rules run by one deterministic engine.

A rule set is data, never code. `parse_rules` accepts only the menu below,
`describe` reads it back in plain English and `RulesStrategy` turns it into
target weights through the same `decide` path as every shipped strategy.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from portfolio_mcp.backtest.engine import TRADING_DAYS, BacktestError, MarketView
from portfolio_mcp.price_store import UNIVERSE

RULES_STRATEGY = "rules"
RULES_VERSION = 1
MAX_SYMBOLS = 20
MAX_CONDITIONS = 6
MAX_DAYS = 250
MAX_VALUE = Decimal(1_000_000)
_HUNDRED = Decimal(100)
_ANNUAL = TRADING_DAYS.sqrt()

# name -> (label, smallest day count; None means the indicator takes no days, unit)
INDICATORS: Mapping[str, tuple[str, int | None, str]] = {
    "price": ("Price (adjusted close)", None, "dollars"),
    "moving_average": ("Moving average of the price", 2, "dollars"),
    "momentum": ("Return over N days", 1, "percent"),
    "volatility": ("Volatility over N days (annualized)", 2, "percent"),
    "price_vs_average": ("Price versus its moving average", 2, "percent"),
}
OPERATORS: Mapping[str, str] = {
    "above": "is above",
    "below": "is below",
    "crosses_above": "crosses above",
    "crosses_below": "crosses below",
}
RANK_ORDERS: Mapping[str, str] = {"highest": "Highest first", "lowest": "Lowest first"}
WEIGHTINGS: Mapping[str, str] = {
    "equal_slots": "Equal slots; an empty slot stays in cash",
    "equal_selected": "Split everything equally among the symbols held",
    "fixed": "A fixed percent for each symbol held; the rest stays in cash",
}
REBALANCES: Mapping[str, str] = {
    "on_change": "Only when the symbols held change",
    "monthly": "When they change, and after the first close of each month",
    "daily": "After every close",
}


@dataclass(frozen=True)
class Measure:
    indicator: str
    days: int | None = None
    value: Decimal | None = None  # a fixed number instead of an indicator

    def to_dict(self) -> dict[str, object]:
        if self.value is not None:
            return {"value": _plain(self.value)}
        if self.days is None:
            return {"indicator": self.indicator}
        return {"indicator": self.indicator, "days": self.days}

    def text(self) -> str:
        if self.value is not None:
            return _plain(self.value)
        days = self.days
        return {
            "price": "its price",
            "moving_average": f"its {days}-day moving average",
            "momentum": f"its {days}-day return (%)",
            "volatility": f"its {days}-day annualized volatility (%)",
            "price_vs_average": f"its price versus its {days}-day average (%)",
        }[self.indicator]


@dataclass(frozen=True)
class Condition:
    left: Measure
    op: str
    right: Measure

    def to_dict(self) -> dict[str, object]:
        return {
            "left": self.left.to_dict(),
            "op": self.op,
            "right": self.right.to_dict(),
        }

    def text(self) -> str:
        return f"{self.left.text()} {OPERATORS[self.op]} {self.right.text()}"


@dataclass(frozen=True)
class Rank:
    by: Measure
    order: str
    top: int


@dataclass(frozen=True)
class RuleSet:
    universe: tuple[str, ...]
    entry: tuple[Condition, ...]
    exit: tuple[Condition, ...]
    rank: Rank | None
    weighting: str
    percent: Decimal | None
    rebalance: str

    @property
    def slots(self) -> int:
        return self.rank.top if self.rank else len(self.universe)

    def to_dict(self) -> dict[str, object]:
        weight: dict[str, object] = {"kind": self.weighting}
        if self.percent is not None:
            weight["percent"] = _plain(self.percent)
        return {
            "version": RULES_VERSION,
            "universe": list(self.universe),
            "entry": [condition.to_dict() for condition in self.entry],
            "exit": [condition.to_dict() for condition in self.exit],
            "rank": (
                {
                    "by": self.rank.by.to_dict(),
                    "order": self.rank.order,
                    "top": self.rank.top,
                }
                if self.rank
                else None
            ),
            "weight": weight,
            "rebalance": self.rebalance,
        }

    def canonical(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)


def rule_menu() -> dict[str, object]:
    """Everything the rule builder may offer; the form draws only from this."""
    return {
        "version": RULES_VERSION,
        "symbols": list(UNIVERSE),
        "max_symbols": MAX_SYMBOLS,
        "max_conditions": MAX_CONDITIONS,
        "max_days": MAX_DAYS,
        "max_value": str(MAX_VALUE),
        "indicators": [
            {"name": name, "label": label, "min_days": days, "unit": unit}
            for name, (label, days, unit) in INDICATORS.items()
        ],
        "operators": [
            {"name": name, "label": label} for name, label in OPERATORS.items()
        ],
        "rank_orders": [
            {"name": name, "label": label} for name, label in RANK_ORDERS.items()
        ],
        "weightings": [
            {"name": name, "label": label} for name, label in WEIGHTINGS.items()
        ],
        "rebalances": [
            {"name": name, "label": label} for name, label in REBALANCES.items()
        ],
    }


def _plain(number: Decimal) -> str:
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _fields(value: object, label: str, allowed: set[str]) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise BacktestError(f"{label} must be an object")
    unknown = sorted(str(key) for key in set(value) - allowed)
    if unknown:
        raise BacktestError(
            f"{label} has fields outside the menu: {', '.join(unknown)}"
        )
    return value


def _choice(value: object, label: str, choices: Mapping[str, object]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise BacktestError(f"{label} must be one of: {', '.join(choices)}")
    return value


def _whole(value: object, label: str, low: int, high: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not low <= value <= high
    ):
        raise BacktestError(f"{label} must be a whole number from {low} to {high}")
    return value


def _number(value: object, label: str, low: Decimal, high: Decimal) -> Decimal:
    try:
        number = Decimal(value) if isinstance(value, str) else Decimal("NaN")
    except InvalidOperation:
        number = Decimal("NaN")
    if (
        not number.is_finite()
        or not low <= number <= high
        or number != number.quantize(Decimal("0.000001"))
    ):
        raise BacktestError(
            f"{label} must be a number from {_plain(low)} to {_plain(high)} "
            "with at most 6 decimal places, written as text"
        )
    return number + 0  # drops a negative zero


def _measure(value: object, label: str, *, fixed: bool) -> Measure:
    fields = _fields(value, label, {"indicator", "days", "value"})
    if "value" in fields:
        if not fixed or len(fields) != 1:
            raise BacktestError(f"{label} must be an indicator")
        return Measure(
            "value", value=_number(fields["value"], label, -MAX_VALUE, MAX_VALUE)
        )
    indicator = _choice(fields.get("indicator"), f"{label} indicator", INDICATORS)
    minimum = INDICATORS[indicator][1]
    if minimum is None:
        if fields.get("days") is not None:
            raise BacktestError(f"{label}: {indicator} takes no days")
        return Measure(indicator)
    return Measure(
        indicator, _whole(fields.get("days"), f"{label} days", minimum, MAX_DAYS)
    )


def _conditions(value: object, label: str) -> tuple[Condition, ...]:
    if not isinstance(value, list) or len(value) > MAX_CONDITIONS:
        raise BacktestError(
            f"{label} must be a list of at most {MAX_CONDITIONS} conditions"
        )
    conditions = []
    for number, item in enumerate(value, start=1):
        name = f"{label} condition {number}"
        fields = _fields(item, name, {"left", "op", "right"})
        condition = Condition(
            _measure(fields.get("left"), f"{name} left side", fixed=False),
            _choice(fields.get("op"), f"{name} comparison", OPERATORS),
            _measure(fields.get("right"), f"{name} right side", fixed=True),
        )
        if condition.left == condition.right:
            raise BacktestError(f"{name} compares a measure with itself")
        conditions.append(condition)
    if len(set(conditions)) != len(conditions):
        raise BacktestError(f"{label} repeats a condition")
    return tuple(conditions)


def parse_rules(value: object) -> RuleSet:
    """Validate a rule set against the menu; anything else is refused."""
    fields = _fields(
        value,
        "Rules",
        {"version", "universe", "entry", "exit", "rank", "weight", "rebalance"},
    )
    if fields.get("version") != RULES_VERSION or isinstance(fields["version"], bool):
        raise BacktestError(f"Rules version must be {RULES_VERSION}")
    universe = fields.get("universe")
    if (
        not isinstance(universe, list)
        or not 1 <= len(universe) <= MAX_SYMBOLS
        or not all(isinstance(symbol, str) for symbol in universe)
    ):
        raise BacktestError(f"Choose 1 to {MAX_SYMBOLS} symbols")
    if len(set(universe)) != len(universe):
        raise BacktestError("Symbols must not repeat")
    unknown = [symbol for symbol in universe if symbol not in UNIVERSE]
    if unknown:
        raise BacktestError(f"Not in the universe: {', '.join(unknown)}")
    entry = _conditions(fields.get("entry", []), "Buy")
    exit_ = _conditions(fields.get("exit", []), "Sell")
    if not exit_ and any(condition.op.startswith("crosses") for condition in entry):
        raise BacktestError(
            "A buy condition that uses 'crosses' is true for one session only, "
            "so it needs at least one sell condition"
        )
    rank = None
    if fields.get("rank") is not None:
        ranked = _fields(fields["rank"], "Ranking", {"by", "order", "top"})
        rank = Rank(
            _measure(ranked.get("by"), "Ranking score", fixed=False),
            _choice(ranked.get("order"), "Ranking order", RANK_ORDERS),
            _whole(ranked.get("top"), "Ranking top", 1, len(universe)),
        )
    weight = _fields(fields.get("weight"), "Weights", {"kind", "percent"})
    weighting = _choice(weight.get("kind"), "Weights kind", WEIGHTINGS)
    percent = None
    slots = rank.top if rank else len(universe)
    if weighting == "fixed":
        percent = _number(
            weight.get("percent"), "Weight percent", Decimal("0.01"), _HUNDRED
        )
        if percent * slots > _HUNDRED:
            raise BacktestError(
                f"{_plain(percent)}% for each of up to {slots} symbols "
                "is more than 100%"
            )
    elif weight.get("percent") is not None:
        raise BacktestError("Only fixed weights take a percent")
    return RuleSet(
        tuple(universe),
        entry,
        exit_,
        rank,
        weighting,
        percent,
        _choice(fields.get("rebalance"), "Rebalance", REBALANCES),
    )


def describe(rules: RuleSet) -> list[str]:
    """The exact rules in plain English, generated from what will run."""
    lines = [f"Universe: {', '.join(rules.universe)}."]
    entry = "; ".join(condition.text() for condition in rules.entry)
    exit_ = "; ".join(condition.text() for condition in rules.exit)
    if rules.exit:
        lines.append(
            f"Buy a symbol when all of these are true: {entry}."
            if rules.entry
            else "Buy every symbol that no sell condition applies to."
        )
        lines.append(
            "Sell it when any of these is true: "
            f"{exit_}. Its weight becomes 0 and the money stays in cash."
        )
    elif rules.entry:
        lines.append(
            f"Hold a symbol only while all of these are true: {entry}. "
            "Otherwise its weight is 0 and the money stays in cash."
        )
    else:
        lines.append("Every symbol qualifies on every session.")
    if rules.rank:
        lines.append(
            f"Of the symbols that qualify, hold only the top {rules.rank.top} by "
            f"{rules.rank.order} {rules.rank.by.text().removeprefix('its ')}; "
            "the others get weight 0."
        )
    slots = rules.slots
    lines.append(
        {
            "equal_slots": (
                f"Each symbol held gets 1/{slots} of the portfolio; "
                "unused shares stay in cash."
            ),
            "equal_selected": (
                "The whole portfolio is split equally among the symbols held; "
                "with none held it is all cash."
            ),
            "fixed": (
                f"Each symbol held gets {_plain(rules.percent or Decimal(0))}% of "
                "the portfolio; the rest stays in cash."
            ),
        }[rules.weighting]
    )
    lines.append(
        {
            "on_change": (
                "It trades on its first decision and when the symbols held change."
            ),
            "monthly": (
                "It trades on its first decision, when the symbols held change and "
                "after the first close of each month."
            ),
            "daily": "It sets its target weights after every close.",
        }[rules.rebalance]
        + " Decisions use adjusted closes after the close and fill at the next open. "
        "A measure without enough history counts as not true."
    )
    return lines


class _Series:
    """One symbol's closes with running sums, so each measure is O(1) per day."""

    def __init__(self) -> None:
        self.closes: list[Decimal] = []
        self._sum = [Decimal(0)]
        self._returns = [Decimal(0)]
        self._squares = [Decimal(0)]

    def extend(self, closes: Sequence[Decimal]) -> None:
        for close in closes:
            change = close / self.closes[-1] - 1 if self.closes else Decimal(0)
            self.closes.append(close)
            self._sum.append(self._sum[-1] + close)
            self._returns.append(self._returns[-1] + change)
            self._squares.append(self._squares[-1] + change * change)

    def measure(self, measure: Measure, index: int) -> Decimal | None:
        """The measure after the close of bar `index`; None without enough history."""
        if measure.value is not None:
            return measure.value
        if index < 0:
            return None
        close, days = self.closes[index], measure.days or 0
        if measure.indicator == "price":
            return close
        if measure.indicator == "momentum":
            return (
                (close / self.closes[index - days] - 1) * _HUNDRED
                if index >= days
                else None
            )
        if measure.indicator == "volatility":
            if index < days:
                return None
            total = self._returns[index + 1] - self._returns[index + 1 - days]
            squares = self._squares[index + 1] - self._squares[index + 1 - days]
            variance = max((squares - total * total / days) / (days - 1), Decimal(0))
            return variance.sqrt() * _ANNUAL * _HUNDRED
        if index + 1 < days:
            return None
        average = (self._sum[index + 1] - self._sum[index + 1 - days]) / days
        if measure.indicator == "moving_average":
            return average
        return (close / average - 1) * _HUNDRED

    def holds(self, condition: Condition, index: int) -> bool:
        left = self.measure(condition.left, index)
        right = self.measure(condition.right, index)
        if left is None or right is None:
            return False
        if condition.op == "above":
            return left > right
        if condition.op == "below":
            return left < right
        before = self.measure(condition.left, index - 1)
        other = self.measure(condition.right, index - 1)
        if before is None or other is None:
            return False
        if condition.op == "crosses_above":
            return left > right and before <= other
        return left < right and before >= other


def _equal_share(parts: int) -> Decimal:
    """1/parts, never rounded up: the parts must not add up to more than 1."""
    share = Decimal(1) / parts
    return share if share * parts <= 1 else share.next_minus()


class RulesStrategy:
    """Runs one saved rule set. Its only parameter is the canonical rules text."""

    name = RULES_STRATEGY

    def __init__(self, rules: str) -> None:
        if not isinstance(rules, str):
            raise BacktestError("Rules must be JSON text")
        try:
            parsed = json.loads(rules)
        except ValueError as error:
            raise BacktestError("Rules must be JSON text") from error
        self.rules = parse_rules(parsed)
        self._reset()

    @property
    def params(self) -> Mapping[str, str]:
        return {"rules": self.rules.canonical()}

    @property
    def symbols(self) -> Sequence[str]:
        return self.rules.universe

    def _reset(self) -> None:
        self._series = {symbol: _Series() for symbol in self.rules.universe}
        self._held = dict.fromkeys(self.rules.universe, False)
        self._selections: list[tuple[str, ...]] = []
        self._days: list = []

    def target_weights(self, view: MarketView) -> Mapping[str, Decimal] | None:
        rules = self.rules
        history = {symbol: view.history(symbol) for symbol in rules.universe}
        days = [bar.bar_date for bar in history[rules.universe[0]]]
        done = len(self._days)
        # Positions follow from replaying every visible session in order; a
        # view that is not a continuation of the last one starts over.
        if done > len(days) or self._days != days[:done]:
            self._reset()
            done = 0
        for symbol, bars in history.items():
            if [bar.bar_date for bar in bars[done:]] != days[done:]:
                raise BacktestError(
                    f"{symbol} and {rules.universe[0]} cover different sessions"
                )
            self._series[symbol].extend([bar.adjusted_close for bar in bars[done:]])
        for index in range(done, len(days)):
            self._selections.append(self._select(index))
        self._days = days
        today = self._selections[-1]
        before = self._selections[-2] if len(days) > 1 else ()
        new_month = len(days) < 2 or days[-1].month != days[-2].month
        due = rules.rebalance == "daily" or (rules.rebalance == "monthly" and new_month)
        if set(today) == set(before) and not due and not view.opening:
            return None
        if rules.weighting == "fixed":
            share = (rules.percent or Decimal(0)) / _HUNDRED
        elif rules.weighting == "equal_selected":
            share = _equal_share(len(today)) if today else Decimal(0)
        else:
            share = _equal_share(rules.slots)
        return {
            symbol: share if symbol in today else Decimal(0)
            for symbol in rules.universe
        }

    def _select(self, index: int) -> tuple[str, ...]:
        rules = self.rules
        for symbol, series in self._series.items():
            entered = all(series.holds(condition, index) for condition in rules.entry)
            if not rules.exit:
                self._held[symbol] = entered
            elif any(series.holds(condition, index) for condition in rules.exit):
                self._held[symbol] = False
            elif entered:
                self._held[symbol] = True
        held = [symbol for symbol in rules.universe if self._held[symbol]]
        if rules.rank is None:
            return tuple(held)
        scored = [
            (score, symbol)
            for symbol in held
            if (score := self._series[symbol].measure(rules.rank.by, index)) is not None
        ]
        # A stable sort keeps the universe's order between equal scores.
        scored.sort(key=lambda item: item[0], reverse=rules.rank.order == "highest")
        return tuple(symbol for _, symbol in scored[: rules.rank.top])
