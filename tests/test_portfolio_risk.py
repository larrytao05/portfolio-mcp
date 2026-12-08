from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from portfolio_mcp.portfolio_risk import (
    DAILY_LOSS_LIMIT_REACHED,
    DRAWDOWN_LIMIT_REACHED,
    POSITION_CAP_EXCEEDED,
    RISK_STATE_UNAVAILABLE,
    MandateBudget,
    PortfolioSnapshot,
    RiskLimits,
    breaker,
    buy_violation,
    plan_orders,
    tightest,
)

SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]


def decimals(low: str, high: str, places: int = 2):
    return st.decimals(
        min_value=Decimal(low),
        max_value=Decimal(high),
        places=places,
        allow_nan=False,
        allow_infinity=False,
    )


optional_fraction = st.none() | decimals("0.01", "1", 4)
optional_percent = st.none() | decimals("0.1", "100", 2)


@st.composite
def limits(draw) -> RiskLimits:
    return RiskLimits(
        draw(optional_fraction), draw(optional_percent), draw(optional_percent)
    )


@st.composite
def portfolios(draw) -> PortfolioSnapshot:
    symbols = draw(st.lists(st.sampled_from(SYMBOLS), unique=True, max_size=6))
    prices = {symbol: draw(decimals("0.01", "5000")) for symbol in SYMBOLS}
    holdings = {symbol: draw(decimals("0", "500", 4)) for symbol in symbols}
    cash = draw(decimals("0", "1000000"))
    equity = cash + sum(
        (holdings[symbol] * prices[symbol] for symbol in symbols), start=Decimal("0")
    )
    committed = {
        symbol: draw(decimals("0", "20000"))
        for symbol in draw(st.lists(st.sampled_from(SYMBOLS), unique=True, max_size=3))
    }
    if draw(st.booleans()):
        del prices[draw(st.sampled_from(SYMBOLS))]
    return PortfolioSnapshot(
        equity=equity,
        day_start_equity=equity * draw(decimals("0.8", "1.3", 4)),
        peak_equity=equity * draw(decimals("1", "1.6", 4)),
        holdings=holdings,
        prices=prices,
        committed_buys=committed,
    )


@st.composite
def targets(draw) -> dict[str, Decimal]:
    symbols = draw(st.lists(st.sampled_from(SYMBOLS), unique=True, max_size=6))
    raw = {symbol: draw(decimals("0", "1", 4)) for symbol in symbols}
    total = sum(raw.values(), start=Decimal("0"))
    if total <= 1:
        return raw
    return {
        symbol: (weight / total).quantize(Decimal("0.0001"), "ROUND_FLOOR")
        for symbol, weight in raw.items()
    }


@st.composite
def budgets(draw) -> MandateBudget:
    return MandateBudget(
        draw(
            st.none() | st.frozensets(st.sampled_from(SYMBOLS), max_size=6),
        ),
        draw(st.none() | decimals("-100", "500000")),
        draw(st.none() | st.integers(-1, 8)),
    )


@settings(max_examples=1500, deadline=None)
@given(portfolios(), targets(), limits(), budgets())
def test_no_order_set_exceeds_a_cap_or_a_mandate_bound(
    snapshot, weights, risk, budget
) -> None:
    plan = plan_orders(snapshot, weights, risk, budget)
    assert plan == plan_orders(snapshot, weights, risk, budget)

    if breaker(snapshot, risk) is not None or snapshot.equity <= 0:
        assert plan.orders == ()
        assert plan.breaker is not None
        return
    assert plan.breaker is None
    assert len({order.symbol for order in plan.orders}) == len(plan.orders)
    for order in plan.orders:
        assert order.quantity > 0
        assert order.quantity == order.quantity.to_integral_value()
        assert order.price == snapshot.prices[order.symbol]
        assert order.symbol in weights
        if budget.allowed_symbols is not None:
            assert order.symbol in budget.allowed_symbols
        held = snapshot.holdings.get(order.symbol, Decimal("0"))
        if order.side == "sell":
            assert order.quantity <= held
            continue
        assert order.side == "buy"
        after = (
            held * order.price
            + snapshot.committed_buys.get(order.symbol, Decimal("0"))
            + order.notional
        )
        assert after <= weights[order.symbol] * snapshot.equity
        if risk.max_position_weight is not None:
            assert after <= risk.max_position_weight * snapshot.equity
            assert buy_violation(snapshot, risk, order.symbol, order.notional) is None
    if budget.remaining_orders is not None:
        assert len(plan.orders) <= max(budget.remaining_orders, 0)
    if budget.remaining_notional is not None:
        spent = sum((order.notional for order in plan.orders), start=Decimal("0"))
        assert spent <= max(budget.remaining_notional, Decimal("0"))


@settings(max_examples=500, deadline=None)
@given(portfolios(), limits(), limits(), st.sampled_from(SYMBOLS), decimals("0", "1e6"))
def test_a_mandate_can_only_tighten_the_hard_limits(
    snapshot, hard, mandate, symbol, notional
) -> None:
    combined = tightest(hard, mandate)
    for limit in (hard, mandate):
        if buy_violation(snapshot, limit, symbol, notional) is not None:
            assert buy_violation(snapshot, combined, symbol, notional) is not None
        if breaker(snapshot, limit) is not None:
            assert plan_orders(snapshot, {symbol: Decimal("1")}, combined).orders == ()


def _snapshot(**changes) -> PortfolioSnapshot:
    values = {
        "equity": Decimal("100000"),
        "day_start_equity": Decimal("100000"),
        "peak_equity": Decimal("100000"),
        "holdings": {"AAA": Decimal("100")},
        "prices": {"AAA": Decimal("100"), "BBB": Decimal("50")},
        "committed_buys": {},
    }
    return PortfolioSnapshot(**{**values, **changes})


def test_whole_share_orders_move_toward_capped_targets() -> None:
    plan = plan_orders(
        _snapshot(),
        {"AAA": Decimal("0.05"), "BBB": Decimal("0.40")},
        RiskLimits(max_position_weight=Decimal("0.25")),
    )

    assert [(o.symbol, o.side, o.quantity) for o in plan.orders] == [
        ("AAA", "sell", Decimal("50")),
        ("BBB", "buy", Decimal("500")),
    ]


def test_daily_loss_and_drawdown_breakers_override_targets() -> None:
    loss = _snapshot(equity=Decimal("97000"))
    drawdown = _snapshot(equity=Decimal("90000"), day_start_equity=Decimal("90000"))
    target = {"BBB": Decimal("0.1")}

    assert plan_orders(
        loss, target, RiskLimits(max_daily_loss_pct=Decimal("3"))
    ) == plan_orders(loss, target, RiskLimits(max_daily_loss_pct=Decimal("3")))
    assert (
        plan_orders(loss, target, RiskLimits(max_daily_loss_pct=Decimal("3"))).breaker
        == DAILY_LOSS_LIMIT_REACHED
    )
    assert plan_orders(
        loss, target, RiskLimits(max_daily_loss_pct=Decimal("3.01"))
    ).orders
    tripped = plan_orders(drawdown, target, RiskLimits(max_drawdown_pct=Decimal("10")))
    assert (tripped.orders, tripped.breaker) == ((), DRAWDOWN_LIMIT_REACHED)


def test_unknown_state_fails_closed() -> None:
    limits = RiskLimits(Decimal("0.5"), Decimal("5"), Decimal("10"))

    assert breaker(_snapshot(peak_equity=Decimal("NaN")), limits) == (
        RISK_STATE_UNAVAILABLE
    )
    assert (
        buy_violation(_snapshot(prices={}), limits, "AAA", Decimal("1"))
        == RISK_STATE_UNAVAILABLE
    )
    assert (
        buy_violation(_snapshot(), limits, "AAA", Decimal("40000.01"))
        == POSITION_CAP_EXCEEDED
    )
    assert buy_violation(_snapshot(), limits, "AAA", Decimal("40000")) is None
    assert plan_orders(_snapshot(equity=Decimal("0")), {}, RiskLimits()).breaker == (
        RISK_STATE_UNAVAILABLE
    )


def test_invalid_targets_are_rejected() -> None:
    for weights in (
        {"AAA": Decimal("-0.1")},
        {"AAA": Decimal("0.6"), "BBB": Decimal("0.5")},
    ):
        with pytest.raises(ValueError):
            plan_orders(_snapshot(), weights, RiskLimits())
