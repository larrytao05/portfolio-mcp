from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.backtest import (
    BacktestError,
    BuyAndHold,
    Costs,
    HoldoutError,
    LookAheadError,
    list_backtest_runs,
    run_backtest,
    simulate,
    trial_count,
)
from portfolio_mcp.backtest import __main__ as cli
from portfolio_mcp.price_store import (
    DailyBar,
    read_bars_csv,
    sync_universe,
    upsert_daily_bars,
)
from portfolio_mcp.schema import BacktestRunRecord, DailyBarRecord
from tests.tenant_support import owner_database

FIXTURE = Path(__file__).parent / "fixtures" / "daily_bars_2023_2024.csv"
NOW = datetime(2026, 12, 8, 20, tzinfo=UTC)
START, END = date(2023, 1, 1), date(2024, 12, 31)


def bars(symbol, opens_and_closes, first=date(2024, 1, 1)):
    return [
        DailyBar(
            symbol,
            first + timedelta(days=offset),
            Decimal(open_),
            Decimal(max(open_, close)),
            Decimal(min(open_, close)),
            Decimal(close),
            1000,
            Decimal(close),
            "fake",
        )
        for offset, (open_, close) in enumerate(opens_and_closes)
    ]


class Fixed:
    name = "fixed"
    params = {}

    def __init__(self, schedule, symbols=("AAA", "BBB")):
        self.schedule = schedule
        self.symbols = symbols
        self.seen = []

    def target_weights(self, view):
        self.seen.append(view.as_of)
        return self.schedule.get(len(self.seen) - 1)


class Peeker:
    name = "peeker"
    params = {}
    symbols = ("SPY",)

    def __init__(self, read):
        self.read = read

    def target_weights(self, view):
        self.read(view, view.as_of + timedelta(days=1))
        return {"SPY": Decimal(1)}


def fixture_database(tmp_path):
    database = owner_database(
        f"sqlite:///{tmp_path / 'backtest.sqlite'}", clock=lambda: NOW
    )
    sync_universe(database)
    frozen = read_bars_csv(FIXTURE)
    for symbol in sorted({bar.symbol for bar in frozen}):
        upsert_daily_bars(
            database, symbol, [bar for bar in frozen if bar.symbol == symbol]
        )
    return database


def test_golden_buy_and_hold_spy_matches_hand_computed_return(tmp_path):
    database = fixture_database(tmp_path)

    run = run_backtest(database, BuyAndHold("SPY"), START, END)

    # Decide on 2023-01-03, buy at the 2023-01-04 open of 383.18 scaled to
    # adjusted prices (366.02 / 383.76), plus 5 bps slippage and a 1 bps fee:
    #   fill   = 383.18 * 366.02 / 383.76 * 1.0005      = 365.649545
    #   shares = 100000 / (fill * 1.0001), rounded down = 273.458568
    #   final  = 273.458568 * 574.76 (2024-12-31 adjusted close) = 157173.05
    assert run.metrics.final_equity == Decimal("157173.05")
    assert run.metrics.total_return == Decimal("0.571730")
    # 501 daily returns: 1.571730 ** (252 / 501) - 1
    assert run.metrics.annual_return == Decimal("0.255385")
    assert run.trade_count == 1
    assert (run.start_date, run.end_date) == (date(2023, 1, 3), date(2024, 12, 31))
    assert run.sessions == 502
    assert run.benchmark_symbol == "SPY"
    assert run.benchmark == run.metrics
    assert run.equity_curve[0] == (
        date(2023, 1, 3),
        Decimal("100000.00"),
        Decimal("100000.00"),
    )
    assert run.equity_curve[-1][1] == Decimal("157173.05")
    assert Decimal("0.09") < run.metrics.max_drawdown < Decimal("0.11")
    assert run.metrics.sharpe is not None and run.metrics.sharpe > 1
    # One purchase of the whole account over just under two years.
    assert Decimal("0.35") < run.metrics.turnover < Decimal("0.45")


def test_run_is_deterministic_and_counts_each_trial(tmp_path):
    database = fixture_database(tmp_path)

    first = run_backtest(database, BuyAndHold("SPY"), START, END)
    second = run_backtest(database, BuyAndHold("QQQ"), START, END)
    third = run_backtest(database, BuyAndHold("SPY"), START, END)

    assert [run.trial_number for run in (first, second, third)] == [1, 2, 3]
    assert trial_count(database, "buy_and_hold") == 3
    assert trial_count(database, "other") == 0
    assert third.metrics == first.metrics
    assert third.equity_curve == first.equity_curve
    assert third.data_fingerprint == first.data_fingerprint
    assert second.params == {"symbol": "QQQ"}
    assert second.metrics != second.benchmark
    assert second.benchmark == first.metrics
    assert list_backtest_runs(database, "buy_and_hold") == [third, second, first]
    assert list_backtest_runs(database, "other") == []


@pytest.mark.parametrize(
    "read",
    [
        lambda view, day: view.bar("SPY", day),
        lambda view, day: view.history("SPY", end=day),
    ],
)
def test_strategy_reading_a_future_bar_is_rejected_and_not_recorded(tmp_path, read):
    database = fixture_database(tmp_path)

    with pytest.raises(LookAheadError, match="2023-01-04 while deciding on 2023-01-03"):
        run_backtest(database, Peeker(read), START, END)

    assert list_backtest_runs(database) == []


def test_strategy_sees_only_bars_up_to_the_decision_day():
    seen = []

    class Recorder(Fixed):
        def target_weights(self, view):
            seen.append(
                (
                    view.as_of,
                    view.latest("AAA").bar_date,
                    [bar.bar_date for bar in view.history("AAA")],
                )
            )
            return None

    series = bars("AAA", [(10, 10)] * 4)
    simulate(Recorder({}, ("AAA",)), {"AAA": series})

    days = [bar.bar_date for bar in series]
    assert seen == [(days[i], days[i], days[: i + 1]) for i in range(3)]


def test_orders_fill_at_the_next_open_with_fee_and_slippage():
    data = {
        "AAA": bars("AAA", [(10, 10), (20, 20), (20, 25), (40, 40)]),
        "BBB": bars("BBB", [(5, 5), (5, 5), (5, 5), (4, 4)]),
    }
    strategy = Fixed(
        {
            0: {"AAA": Decimal("0.5"), "BBB": Decimal(0)},
            2: {"AAA": Decimal(0), "BBB": Decimal(1)},
        },
    )

    result = simulate(strategy, data, Decimal(1000), Costs(Decimal(100), Decimal(100)))

    day = [bar.bar_date for bar in data["AAA"]]
    buy, sell, switch = result.trades
    # Half of 1000 at the next open of 20, not the decision close of 10.
    assert (buy.day, buy.symbol, buy.side) == (day[1], "AAA", "buy")
    assert (buy.quantity, buy.price, buy.fee) == (
        Decimal(25),
        Decimal("20.2"),
        Decimal("5.05"),
    )
    assert (sell.day, sell.side, sell.quantity) == (day[3], "sell", Decimal(25))
    assert (sell.price, sell.fee) == (Decimal("39.6"), Decimal("9.9"))
    cash = (
        Decimal(1000) - Decimal(505) - Decimal("5.05") + Decimal(990) - Decimal("9.9")
    )
    assert cash == Decimal("1470.05")
    # 1470.05 / (4.04 * 1.01), rounded down to a millionth of a share.
    assert (switch.symbol, switch.side, switch.price) == ("BBB", "buy", Decimal("4.04"))
    assert switch.quantity == Decimal("360.271051")
    assert [equity for _, equity in result.curve[:3]] == [
        Decimal(1000),
        Decimal("989.95"),
        Decimal("1114.95"),
    ]
    assert (
        result.curve[3][1]
        == cash
        - switch.quantity * Decimal("4.04") * Decimal("1.01")
        + switch.quantity * 4
    )
    assert strategy.seen == day[:3]


def test_metrics_for_a_known_equity_curve():
    data = {"AAA": bars("AAA", [(100, 100), (100, 110), (99, 99), (99, 121)])}

    metrics = simulate(
        Fixed({0: {"AAA": Decimal(1)}}, ("AAA",)),
        data,
        Decimal(1000),
        Costs(Decimal(0), Decimal(0)),
    ).metrics

    # Equity: 1000, 1100, 990, 1210.
    assert metrics.final_equity == Decimal("1210.00")
    assert metrics.total_return == Decimal("0.210000")
    assert metrics.max_drawdown == Decimal("0.100000")
    assert metrics.annual_return == (Decimal("1.21") ** Decimal(84) - 1).quantize(
        Decimal("0.000001")
    )
    # Daily returns 0.1, -0.1, 2/9: mean 0.074074, sample deviation 0.162668.
    assert metrics.sharpe == Decimal("7.228766")
    # 1000 traded over an average equity of 1075, scaled from 3 to 252 sessions.
    assert metrics.turnover == Decimal("78.139535")


@pytest.mark.parametrize(
    "weights, message",
    [
        ({"AAA": Decimal("0.7"), "BBB": Decimal("0.4")}, "exceed 1"),
        ({"AAA": Decimal("-0.1")}, "non-negative"),
        ({"AAA": 0.5}, "Decimal"),
        ({"AAA": Decimal("NaN")}, "Decimal"),
        ({"CCC": Decimal("0.5")}, "unloaded symbol CCC"),
    ],
)
def test_invalid_target_weights_are_rejected(weights, message):
    data = {
        "AAA": bars("AAA", [(10, 10)] * 3),
        "BBB": bars("BBB", [(5, 5)] * 3),
    }

    with pytest.raises(BacktestError, match=message):
        simulate(Fixed({0: weights}), data)


def test_missing_or_misaligned_bars_fail_closed(tmp_path):
    data = {
        "AAA": bars("AAA", [(10, 10)] * 4),
        "BBB": bars("BBB", [(5, 5)] * 3),
    }
    with pytest.raises(BacktestError, match="BBB does not have a bar"):
        simulate(Fixed({}), data)
    with pytest.raises(BacktestError, match="three sessions"):
        simulate(Fixed({}, ("AAA",)), {"AAA": data["AAA"][:2]})

    database = fixture_database(tmp_path)
    with pytest.raises(BacktestError, match="No stored bars for IWM"):
        run_backtest(database, BuyAndHold("IWM"), START, END)
    with pytest.raises(BacktestError, match="No stored bars for SPY"):
        run_backtest(database, BuyAndHold("SPY"), date(2022, 1, 1), date(2022, 6, 1))
    assert list_backtest_runs(database) == []


def test_session_missing_from_every_loaded_symbol_is_rejected(tmp_path):
    database = fixture_database(tmp_path)
    with database.sessions.begin() as session:
        session.execute(
            delete(DailyBarRecord).where(
                DailyBarRecord.symbol == "SPY",
                DailyBarRecord.bar_date == date(2023, 6, 1),
            )
        )

    with pytest.raises(BacktestError, match="SPY has no stored bar for 2023-06-01"):
        run_backtest(database, BuyAndHold("SPY"), START, END)
    assert list_backtest_runs(database) == []


def test_holdout_sessions_need_an_explicit_holdout_run(tmp_path):
    database = fixture_database(tmp_path)
    upsert_daily_bars(
        database,
        "SPY",
        bars("SPY", [(590, 591), (591, 592), (592, 593)], date(2025, 1, 2)),
    )

    with pytest.raises(HoldoutError, match="2025-01-01 are held out"):
        run_backtest(database, BuyAndHold("SPY"), START, date(2025, 1, 1))
    assert list_backtest_runs(database) == []

    for window in [(START, date(2025, 1, 31)), (START, END)]:
        with pytest.raises(HoldoutError, match="must start on or after 2025-01-01"):
            run_backtest(database, BuyAndHold("SPY"), *window, holdout=True)
    assert list_backtest_runs(database) == []

    in_sample = run_backtest(database, BuyAndHold("SPY"), START, END)
    held_out = run_backtest(
        database, BuyAndHold("SPY"), date(2025, 1, 1), date(2025, 1, 31), holdout=True
    )

    assert (in_sample.holdout, held_out.holdout) == (False, True)
    assert (held_out.trial_number, held_out.sessions) == (2, 3)


def test_trial_numbers_are_unique_per_strategy(tmp_path):
    database = fixture_database(tmp_path)
    run_backtest(database, BuyAndHold("SPY"), START, END)

    with pytest.raises(IntegrityError):
        with database.sessions.begin() as session:
            record = session.get(BacktestRunRecord, 1)
            assert record is not None
            values = {
                column.name: getattr(record, column.name)
                for column in BacktestRunRecord.__table__.columns
                if column.name != "id"
            }
            session.add(BacktestRunRecord(**values))


def test_cli_records_a_run_and_reports_rejections(tmp_path, monkeypatch, capsys):
    fixture_database(tmp_path)
    monkeypatch.setenv(
        "PORTFOLIO_DATABASE_URL", f"sqlite:///{tmp_path / 'backtest.sqlite'}"
    )
    window = ["--start", "2023-01-01", "--end", "2024-12-31"]

    assert cli.main(["--strategy", "buy_and_hold", *window]) == 0
    output = capsys.readouterr().out
    assert "trial=1 holdout=False sessions=502 trades=1" in output
    assert "strategy: total_return=0.571730 annual_return=0.255385" in output

    assert (
        cli.main(["--strategy", "buy_and_hold", "--param", "symbol=IWM", *window]) == 1
    )
    assert "rejected: No stored bars for IWM" in capsys.readouterr().out
    assert (
        cli.main(
            [
                "--strategy",
                "buy_and_hold",
                "--start",
                "2023-01-01",
                "--end",
                "2025-06-30",
            ]
        )
        == 1
    )
    assert "held out" in capsys.readouterr().out
    assert (
        cli.main(
            [
                "--strategy",
                "buy_and_hold",
                "--holdout",
                "--start",
                "2024-06-01",
                "--end",
                "2025-06-30",
            ]
        )
        == 1
    )
    assert "must start on or after 2025-01-01" in capsys.readouterr().out
