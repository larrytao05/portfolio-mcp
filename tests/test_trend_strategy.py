from datetime import date
from decimal import Decimal

import pytest

from portfolio_mcp import bot_tokens
from portfolio_mcp.backtest import (
    STRATEGIES,
    BacktestError,
    MovingAverageTrend,
    list_backtest_runs,
    simulate,
)
from portfolio_mcp.desk_jobs import DeskJobStore
from portfolio_mcp.price_store import read_bars_csv, sync_universe, upsert_daily_bars
from tests.test_backtest import FIXTURE, bars
from tests.test_mandates import OWNER, build

BODY = {
    "strategy": "moving_average_trend",
    "params": {"symbols_csv": "SPY,TLT", "lookback_days": "50"},
    "start_date": "2023-01-01",
    "end_date": "2024-12-31",
    "initial_cash": "100000",
    "fee_bps": "1",
    "slippage_bps": "5",
}


def load_fixture(ctx):
    sync_universe(ctx.database)
    frozen = read_bars_csv(FIXTURE)
    for symbol in ("SPY", "TLT"):
        upsert_daily_bars(
            ctx.database, symbol, [bar for bar in frozen if bar.symbol == symbol]
        )


def test_trend_holds_a_symbol_only_while_it_closes_above_its_average():
    flat, up, down = (10, 10), (12, 12), (8, 8)
    data = {
        "SPY": bars("SPY", [flat] * 20 + [up, up, down, down]),
        "TLT": bars("TLT", [flat] * 24),
    }
    strategy = MovingAverageTrend("spy, tlt", "20")
    assert strategy.params == {"symbols_csv": "SPY,TLT", "lookback_days": "20"}

    result = simulate(strategy, data, Decimal(1000), start=data["SPY"][19].bar_date)

    day = [bar.bar_date for bar in data["SPY"]]
    buy, sell = result.trades
    # Day 20 closes above its 20-day average: half the portfolio at the next open.
    assert (buy.day, buy.symbol, buy.side) == (day[21], "SPY", "buy")
    assert buy.quantity == Decimal("41.666666")
    # Day 22 closes below it: the whole position goes at the next open.
    assert (sell.day, sell.symbol, sell.side) == (day[23], "SPY", "sell")
    assert sell.quantity == buy.quantity
    # Unchanged signals inside a month hold instead of rebalancing every day.
    assert [targets for _, targets in result.decisions] == [
        {"SPY": Decimal(0), "TLT": Decimal(0)},
        {"SPY": Decimal("0.5"), "TLT": Decimal(0)},
        None,
        {"SPY": Decimal(0), "TLT": Decimal(0)},
    ]


def test_trend_waits_for_a_full_average_and_rebalances_each_month():
    data = {
        "SPY": bars("SPY", [(10, 10)] + [(12, 12)] * 20, first=date(2024, 1, 12)),
        "TLT": bars("TLT", [(10, 10)] * 21, first=date(2024, 1, 12)),
    }
    result = simulate(MovingAverageTrend("SPY,TLT", "20"), data, Decimal(1000))
    day = [bar.bar_date for bar in data["SPY"]]
    # 19 closes are not an average: the first buy follows the 20th close, and
    # the first close of February (day[20]) is too late to fill in this window.
    assert [trade.day for trade in result.trades] == [day[20]]
    assert day[20] == date(2024, 2, 1)
    assert [day for day, targets in result.decisions if targets is not None] == [
        day[0],
        day[19],
    ]


@pytest.mark.parametrize(
    ("symbols", "lookback", "message"),
    [
        ("", "50", "Choose 1 to 10 symbols"),
        (",".join(sorted(["SPY"] * 11)), "50", "Choose 1 to 10 symbols"),
        ("SPY,spy", "50", "must not repeat"),
        ("SPY,NOPE", "50", "Not in the universe: NOPE"),
        ("SPY", "19", "from 20 to 250"),
        ("SPY", "251", "from 20 to 250"),
        ("SPY", "5e1", "from 20 to 250"),
        ("SPY", "-50", "from 20 to 250"),
    ],
)
def test_trend_settings_are_bounded(symbols, lookback, message):
    with pytest.raises(BacktestError, match=message):
        MovingAverageTrend(symbols, lookback)


def test_every_shipped_strategy_is_listed_before_it_has_any_data(tmp_path):
    _, client = build(tmp_path)

    body = client.get("/api/strategies").json()

    assert [entry["id"] for entry in body["strategies"]] == sorted(STRATEGIES)
    trend = body["strategies"][1]
    assert trend["shipped"] is True
    assert trend["mandates"] == [] and trend["backtest_run_count"] == 0
    assert "moving average" in trend["description"]
    assert [
        (spec["name"], spec["kind"], spec["default"], spec["minimum"], spec["maximum"])
        for spec in trend["params"]
    ] == [
        ("symbols_csv", "symbols", "SPY,QQQ,EFA,TLT,GLD", 1, 10),
        ("lookback_days", "integer", "200", 20, 250),
    ]
    assert body["backtest_limits"]["holdout_start"] == "2025-01-01"


def test_owner_runs_a_trend_backtest_through_the_stored_run_path(tmp_path):
    ctx, client = build(tmp_path)
    load_fixture(ctx)

    response = client.post("/api/backtest-runs", json=BODY)

    assert response.status_code == 200, response.text
    run = response.json()["run"]
    assert (run["strategy_id"], run["strategy"]) == (
        "moving_average_trend",
        "moving_average_trend",
    )
    assert run["params"] == BODY["params"]
    assert (run["trial_number"], run["strategy_revision"]) == (1, 1)
    assert (run["holdout"], run["sessions"]) == (False, 502)
    assert run["trade_count"] > 2
    assert run["benchmark_symbol"] == "SPY"
    assert Decimal(run["metrics"]["max_drawdown_pct"]) > 0
    listed = client.get("/api/strategies").json()["strategies"][1]
    assert listed["backtest_run_count"] == 1
    detail = client.get(f"/api/backtest-runs/{run['id']}").json()["run"]
    assert len(detail["equity_curve"]) == 502

    again = client.post("/api/backtest-runs", json=BODY).json()["run"]
    assert again["metrics"] == run["metrics"]
    assert (again["trial_number"], again["strategy_revision"]) == (2, 1)
    changed = {**BODY, "params": {**BODY["params"], "lookback_days": "100"}}
    assert (
        client.post("/api/backtest-runs", json=changed).json()["run"][
            "strategy_revision"
        ]
        == 2
    )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"strategy": "nope"}, "Unknown strategy"),
        ({"params": {"symbols_csv": "SPY"}}, "Settings must be exactly"),
        (
            {"params": {**BODY["params"], "extra": "1"}},
            "Settings must be exactly",
        ),
        ({"params": {**BODY["params"], "lookback_days": "500"}}, "from 20 to 250"),
        ({"params": {**BODY["params"], "symbols_csv": "SPY,NOPE"}}, "universe"),
        ({"params": {**BODY["params"], "symbols_csv": "SPY,QQQ"}}, "No stored bars"),
        (
            {"strategy": "buy_and_hold", "params": {"symbol": "NOPE"}},
            "symbol from the universe",
        ),
        ({"end_date": "2025-01-01"}, "held out"),
        ({"start_date": "2024-12-31", "end_date": "2023-01-01"}, "after end"),
        ({"initial_cash": "999"}, "Starting cash"),
        ({"initial_cash": "NaN"}, "Starting cash"),
        ({"initial_cash": "1e12"}, "Starting cash"),
        ({"fee_bps": "-1"}, "Fee must be"),
        ({"slippage_bps": "101"}, "Slippage must be"),
    ],
)
def test_rejected_backtest_requests_record_nothing(tmp_path, changes, message):
    ctx, client = build(tmp_path)
    load_fixture(ctx)

    response = client.post("/api/backtest-runs", json={**BODY, **changes})

    assert response.status_code == 422, response.text
    assert message in response.json()["detail"]
    assert list_backtest_runs(ctx.database) == []


def test_malformed_backtest_requests_are_rejected(tmp_path):
    ctx, client = build(tmp_path)
    load_fixture(ctx)
    for body in (
        {**BODY, "holdout": True},
        {**BODY, "strategy_id": "other"},
        {**BODY, "start_date": "soon"},
        {**BODY, "params": {**BODY["params"], "lookback_days": 50}},
        {key: value for key, value in BODY.items() if key != "fee_bps"},
    ):
        assert client.post("/api/backtest-runs", json=body).status_code == 422
    assert list_backtest_runs(ctx.database) == []


def test_only_the_owner_can_run_a_backtest(tmp_path):
    ctx, client = build(tmp_path, owner_token="owner-test-token")
    load_fixture(ctx)
    for role in bot_tokens.ROLE_SCOPES:
        token = client.post(
            "/api/bot-tokens", json={"name": f"{role}-bot", "role": role}, headers=OWNER
        ).json()["token"]
        response = client.post(
            "/api/backtest-runs",
            json=BODY,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 403, role
    assert client.post("/api/backtest-runs", json=BODY).status_code == 401
    assert list_backtest_runs(ctx.database) == []
    assert (
        client.post("/api/backtest-runs", json=BODY, headers=OWNER).status_code == 200
    )
    assert date.fromisoformat(list_backtest_runs(ctx.database)[0].end_date.isoformat())


def test_trend_takes_its_opening_position_on_a_midmonth_start():
    data = {
        "SPY": bars("SPY", [(10, 10)] * 20 + [(12, 12)] * 8, first=date(2024, 1, 1)),
        "TLT": bars("TLT", [(10, 10)] * 28, first=date(2024, 1, 1)),
    }
    day = [bar.bar_date for bar in data["SPY"]]
    # SPY has been in trend since day[20]; nothing changes after the start.
    result = simulate(
        MovingAverageTrend("SPY,TLT", "20"), data, Decimal(1000), start=day[23]
    )
    assert result.decisions[0] == (day[23], {"SPY": Decimal("0.5"), "TLT": Decimal(0)})
    assert all(targets is None for _, targets in result.decisions[1:])
    assert [(trade.day, trade.symbol) for trade in result.trades] == [(day[24], "SPY")]


def test_scheduled_runs_are_opening_until_one_trades_targets(tmp_path):
    ctx, client = build(tmp_path)
    store = DeskJobStore(ctx.database, STRATEGIES)
    at = ctx.database.now()

    def record(day, status, revision, targets):
        assert store.claim(day, "strategy", "core", at)
        detail = {"strategy_revision": revision, "target_weights": targets}
        store.finish(day, "strategy", "core", status, detail)

    record(date(2024, 1, 2), "ok", 1, None)
    record(date(2024, 1, 3), "halted", 1, {"SPY": "1"})
    assert not store.opened("core", 1)
    record(date(2024, 1, 4), "ok", 1, {"SPY": "1"})
    assert store.opened("core", 1)
    assert not store.opened("core", 2)
    assert not store.opened("other", 1)
    del client
