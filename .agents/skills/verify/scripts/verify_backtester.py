#!/usr/bin/env python3
"""Replay the frozen daily-bar fixture through the backtester in a scratch database."""

import shutil
import sys
import tempfile
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from portfolio_mcp.backtest import (  # noqa: E402
    HOLDOUT_START,
    BuyAndHold,
    Costs,
    HoldoutError,
    LookAheadError,
    list_backtest_runs,
    run_backtest,
    trial_count,
)
from portfolio_mcp.database import Database  # noqa: E402
from portfolio_mcp.price_store import (  # noqa: E402
    read_bars_csv,
    sync_universe,
    upsert_daily_bars,
)
from portfolio_mcp.tenancy import fixture_owner  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/daily_bars_2023_2024.csv"
START, END = date(2023, 1, 1), date(2024, 12, 31)
GOLDEN_RETURN = Decimal("0.571730")


class Peeker:
    name = "verify_peeker"
    params: dict[str, str] = {}
    symbols = ("SPY",)

    def target_weights(self, view):
        view.bar("SPY", view.as_of + timedelta(days=1))
        return {"SPY": Decimal(1)}


def hand_computed_return(spy) -> Decimal:
    """Buy at the second session's adjusted open with 5 bps slippage and 1 bps fee."""
    fill = spy[1].open * spy[1].adjusted_close / spy[1].close * Decimal("1.0005")
    shares = (Decimal(100_000) / (fill * Decimal("1.0001"))).quantize(
        Decimal("0.000001"), rounding=ROUND_DOWN
    )
    cash = Decimal(100_000) - shares * fill * Decimal("1.0001")
    final = shares * spy[-1].adjusted_close + cash
    return (final / Decimal(100_000) - 1).quantize(Decimal("0.000001"))


def main() -> int:
    scratch = Path(tempfile.mkdtemp(prefix="backtester-verify-"))
    failures: list[str] = []

    def check(name: str, passed: bool, detail: str) -> None:
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")
        if not passed:
            failures.append(name)

    try:
        database = fixture_owner(Database(f"sqlite:///{scratch / 'backtest.sqlite'}"))
        sync_universe(database)
        frozen = read_bars_csv(FIXTURE)
        for symbol in sorted({bar.symbol for bar in frozen}):
            upsert_daily_bars(
                database, symbol, [bar for bar in frozen if bar.symbol == symbol]
            )
        spy = [bar for bar in frozen if bar.symbol == "SPY"]

        golden = run_backtest(database, BuyAndHold("SPY"), START, END)
        by_hand = hand_computed_return(spy)
        check(
            "golden",
            golden.metrics.total_return == by_hand == GOLDEN_RETURN,
            f"buy-and-hold SPY returned {golden.metrics.total_return}, "
            f"by hand {by_hand}, frozen {GOLDEN_RETURN}",
        )
        check(
            "metrics",
            golden.metrics.sharpe is not None
            and 0 < golden.metrics.max_drawdown < 1
            and golden.metrics.turnover > 0,
            f"annual_return={golden.metrics.annual_return} "
            f"max_drawdown={golden.metrics.max_drawdown} "
            f"sharpe={golden.metrics.sharpe} turnover={golden.metrics.turnover}",
        )
        free = run_backtest(
            database, BuyAndHold("SPY"), START, END, costs=Costs(Decimal(0), Decimal(0))
        )
        check(
            "costs",
            free.metrics.total_return > golden.metrics.total_return,
            f"without fee and slippage the return is {free.metrics.total_return}",
        )
        other = run_backtest(database, BuyAndHold("QQQ"), START, END)
        check(
            "benchmark",
            other.benchmark == golden.metrics and other.metrics != other.benchmark,
            f"QQQ run returned {other.metrics.total_return} against SPY "
            f"{other.benchmark.total_return}",
        )
        repeat = run_backtest(database, BuyAndHold("SPY"), START, END)
        check(
            "deterministic",
            repeat.metrics == golden.metrics
            and repeat.equity_curve == golden.equity_curve,
            "a repeated run has identical metrics and equity curve",
        )
        check(
            "trials",
            repeat.trial_number == trial_count(database, "buy_and_hold") == 4,
            f"buy_and_hold has {trial_count(database, 'buy_and_hold')} recorded trials",
        )
        before = len(list_backtest_runs(database))
        try:
            run_backtest(database, Peeker(), START, END)
            rejected = "not rejected"
        except LookAheadError as error:
            rejected = str(error)
        check(
            "look-ahead",
            rejected != "not rejected" and len(list_backtest_runs(database)) == before,
            rejected,
        )
        try:
            run_backtest(database, BuyAndHold("SPY"), START, HOLDOUT_START)
            held = "not rejected"
        except HoldoutError as error:
            held = str(error)
        try:
            run_backtest(database, BuyAndHold("SPY"), START, END, holdout=True)
            mixed = "not rejected"
        except HoldoutError as error:
            mixed = str(error)
        check(
            "holdout",
            "not rejected" not in (held, mixed)
            and len(list_backtest_runs(database)) == before,
            f"{held}; {mixed}",
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print("RESULT:", "FAIL " + ",".join(failures) if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
