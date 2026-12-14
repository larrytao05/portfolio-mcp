import argparse
from datetime import date
from decimal import Decimal

from portfolio_mcp.backtest.engine import BacktestError, Costs
from portfolio_mcp.backtest.runs import run_backtest
from portfolio_mcp.backtest.strategies import STRATEGIES
from portfolio_mcp.bootstrap import create_database_url
from portfolio_mcp.database import Database
from portfolio_mcp.tenancy import local_owner


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay a strategy over the stored daily bars and record the run."
    )
    parser.add_argument("--strategy", choices=sorted(STRATEGIES), required=True)
    parser.add_argument(
        "--strategy-id", help="Id shared with its mandates and schedule"
    )
    parser.add_argument("--param", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--initial-cash", type=Decimal, default=Decimal(100_000))
    parser.add_argument("--fee-bps", type=Decimal, default=Costs().fee_bps)
    parser.add_argument("--slippage-bps", type=Decimal, default=Costs().slippage_bps)
    parser.add_argument(
        "--holdout", action="store_true", help="Final run on the held-out sessions"
    )
    args = parser.parse_args(argv)
    if any("=" not in item for item in args.param):
        parser.error("--param takes NAME=VALUE")
    params = dict(item.split("=", 1) for item in args.param)
    try:
        run = run_backtest(
            local_owner(Database(create_database_url())),
            STRATEGIES[args.strategy](**params),
            args.start,
            args.end,
            initial_cash=args.initial_cash,
            costs=Costs(args.fee_bps, args.slippage_bps),
            holdout=args.holdout,
            strategy_id=args.strategy_id,
        )
    except (BacktestError, TypeError) as error:
        print(f"rejected: {error}")
        return 1
    print(
        f"run={run.id} strategy={run.strategy_id} "
        f"revision={run.strategy_revision} trial={run.trial_number} "
        f"holdout={run.holdout} sessions={run.sessions} trades={run.trade_count}"
    )
    for label, metrics in (
        ("strategy", run.metrics),
        (run.benchmark_symbol, run.benchmark),
    ):
        print(
            f"{label}: total_return={metrics.total_return} "
            f"annual_return={metrics.annual_return} "
            f"max_drawdown={metrics.max_drawdown} sharpe={metrics.sharpe} "
            f"turnover={metrics.turnover}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
