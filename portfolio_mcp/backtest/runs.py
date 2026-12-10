import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select

from portfolio_mcp.backtest.engine import (
    CENT,
    BacktestError,
    Costs,
    Metrics,
    Simulation,
    Strategy,
    simulate,
)
from portfolio_mcp.backtest.strategies import BuyAndHold
from portfolio_mcp.database import Database
from portfolio_mcp.price_store import DailyBar, read_daily_bars
from portfolio_mcp.schema import BacktestRunRecord, DailyBarRecord

BENCHMARK_SYMBOL = "SPY"
# Sessions from this date on are the holdout: closed to ordinary runs.
HOLDOUT_START = date(2025, 1, 1)


class HoldoutError(BacktestError):
    pass


@dataclass(frozen=True)
class BacktestRun:
    id: int
    strategy: str
    params: Mapping[str, str]
    trial_number: int
    holdout: bool
    start_date: date
    end_date: date
    sessions: int
    initial_cash: Decimal
    fee_bps: Decimal
    slippage_bps: Decimal
    trade_count: int
    metrics: Metrics
    benchmark_symbol: str
    benchmark: Metrics
    data_fingerprint: str
    equity_curve: tuple[tuple[date, Decimal, Decimal], ...]
    created_at: datetime


def run_backtest(
    database: Database,
    strategy: Strategy,
    start: date,
    end: date,
    *,
    initial_cash: Decimal = Decimal(100_000),
    costs: Costs = Costs(),
    holdout: bool = False,
) -> BacktestRun:
    """Replay a strategy over stored bars and record the run as one more trial."""
    if start > end:
        raise BacktestError("Backtest start must not be after end")
    if end >= HOLDOUT_START and not holdout:
        raise HoldoutError(
            f"Sessions from {HOLDOUT_START} are held out; "
            "pass holdout=True for a final out-of-sample run"
        )
    if holdout and start < HOLDOUT_START:
        raise HoldoutError(
            f"A holdout run must start on or after {HOLDOUT_START}; "
            "in-sample sessions would be recorded as holdout results"
        )
    symbols = sorted({*strategy.symbols, BENCHMARK_SYMBOL})
    bars = {symbol: read_daily_bars(database, symbol, start, end) for symbol in symbols}
    _require_every_stored_session(database, bars, start, end)
    result = simulate(strategy, bars, initial_cash, costs)
    benchmark = simulate(
        BuyAndHold(BENCHMARK_SYMBOL),
        {BENCHMARK_SYMBOL: bars[BENCHMARK_SYMBOL]},
        initial_cash,
        costs,
    )
    with database.sessions.begin() as session:
        trials = session.scalar(
            select(func.count())
            .select_from(BacktestRunRecord)
            .where(BacktestRunRecord.strategy == strategy.name)
        )
        record = BacktestRunRecord(
            strategy=strategy.name,
            params=json.dumps(dict(strategy.params), sort_keys=True),
            trial_number=(trials or 0) + 1,
            holdout=holdout,
            start_date=result.curve[0][0],
            end_date=result.curve[-1][0],
            sessions=len(result.curve),
            initial_cash=initial_cash,
            fee_bps=costs.fee_bps,
            slippage_bps=costs.slippage_bps,
            trade_count=len(result.trades),
            benchmark_symbol=BENCHMARK_SYMBOL,
            data_fingerprint=_fingerprint(bars),
            equity_curve=_curve_json(result, benchmark),
            created_at=database.now(),
            **_metric_columns("", result.metrics),
            **_metric_columns("benchmark_", benchmark.metrics),
        )
        session.add(record)
        session.flush()
        return _run(record)


def list_backtest_runs(
    database: Database, strategy: str | None = None
) -> list[BacktestRun]:
    query = select(BacktestRunRecord).order_by(BacktestRunRecord.id.desc())
    if strategy is not None:
        query = query.where(BacktestRunRecord.strategy == strategy)
    with database.sessions() as session:
        return [_run(record) for record in session.scalars(query)]


def get_backtest_run(database: Database, run_id: int) -> BacktestRun | None:
    with database.sessions() as session:
        record = session.get(BacktestRunRecord, run_id)
        return _run(record) if record is not None else None


def trial_count(database: Database, strategy: str) -> int:
    with database.sessions() as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(BacktestRunRecord)
                .where(BacktestRunRecord.strategy == strategy)
            )
            or 0
        )


def _require_every_stored_session(
    database: Database,
    bars: Mapping[str, Sequence[DailyBar]],
    start: date,
    end: date,
) -> None:
    """The sessions any stored symbol traded are the calendar for the window."""
    with database.sessions() as session:
        sessions = set(
            session.scalars(
                select(DailyBarRecord.bar_date)
                .where(DailyBarRecord.bar_date >= start, DailyBarRecord.bar_date <= end)
                .distinct()
            )
        )
    for symbol, series in bars.items():
        missing = sessions - {bar.bar_date for bar in series}
        if series and missing:
            raise BacktestError(
                f"{symbol} has no stored bar for {min(missing)} "
                f"({len(missing)} sessions missing in the window)"
            )


def _fingerprint(bars: Mapping[str, Sequence[DailyBar]]) -> str:
    digest = hashlib.sha256()
    for symbol in sorted(bars):
        for bar in bars[symbol]:
            digest.update(
                f"{symbol}|{bar.bar_date}|{bar.open}|{bar.close}|"
                f"{bar.adjusted_close}\n".encode()
            )
    return digest.hexdigest()


def _curve_json(result: Simulation, benchmark: Simulation) -> str:
    return json.dumps(
        [
            [day.isoformat(), str(equity.quantize(CENT)), str(other.quantize(CENT))]
            for (day, equity), (_, other) in zip(result.curve, benchmark.curve)
        ],
        separators=(",", ":"),
    )


def _metric_columns(prefix: str, metrics: Metrics) -> dict:
    return {
        f"{prefix}final_equity": metrics.final_equity,
        f"{prefix}total_return": metrics.total_return,
        f"{prefix}annual_return": metrics.annual_return,
        f"{prefix}max_drawdown": metrics.max_drawdown,
        f"{prefix}sharpe": metrics.sharpe,
        f"{prefix}turnover": metrics.turnover,
    }


def _metrics(record: BacktestRunRecord, prefix: str) -> Metrics:
    return Metrics(
        **{
            field: getattr(record, f"{prefix}{field}")
            for field in Metrics.__dataclass_fields__
        }
    )


def _run(record: BacktestRunRecord) -> BacktestRun:
    return BacktestRun(
        id=record.id,
        strategy=record.strategy,
        params=json.loads(record.params),
        trial_number=record.trial_number,
        holdout=record.holdout,
        start_date=record.start_date,
        end_date=record.end_date,
        sessions=record.sessions,
        initial_cash=record.initial_cash,
        fee_bps=record.fee_bps,
        slippage_bps=record.slippage_bps,
        trade_count=record.trade_count,
        metrics=_metrics(record, ""),
        benchmark_symbol=record.benchmark_symbol,
        benchmark=_metrics(record, "benchmark_"),
        data_fingerprint=record.data_fingerprint,
        equity_curve=tuple(
            (date.fromisoformat(day), Decimal(equity), Decimal(other))
            for day, equity, other in json.loads(record.equity_curve)
        ),
        created_at=record.created_at,
    )
