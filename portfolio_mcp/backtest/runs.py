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
from portfolio_mcp.price_store import DEFAULT_START, DailyBar, read_daily_bars
from portfolio_mcp.schema import BacktestRunRecord, DailyBarRecord
from portfolio_mcp.strategy_revisions import (
    STRATEGY_ID,
    params_json,
    resolve_revision,
)
from portfolio_mcp.tenancy import ScopedDatabase

BENCHMARK_SYMBOL = "SPY"
# Sessions from this date on are the holdout: closed to ordinary runs.
HOLDOUT_START = date(2025, 1, 1)


class HoldoutError(BacktestError):
    pass


@dataclass(frozen=True)
class BacktestRun:
    id: int
    strategy_id: str
    strategy_revision: int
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
    database: ScopedDatabase,
    strategy: Strategy,
    start: date,
    end: date,
    *,
    initial_cash: Decimal = Decimal(100_000),
    costs: Costs = Costs(),
    holdout: bool = False,
    strategy_id: str | None = None,
    revision: int | None = None,
) -> BacktestRun:
    """Replay a strategy over stored bars and record the run as one more trial.

    Trials are counted per strategy_id, the id its mandates and schedule use.
    """
    strategy_id = strategy_id or strategy.name
    if not STRATEGY_ID.fullmatch(strategy_id):
        raise BacktestError("strategy_id is invalid")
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
    bars = load_history(database, symbols, end)
    for symbol, series in bars.items():
        if not any(bar.bar_date >= start for bar in series):
            raise BacktestError(f"No stored bars for {symbol} in the window")
    _require_every_stored_session(
        database, bars, min(start, next(iter(bars.values()))[0].bar_date), end
    )
    result = simulate(strategy, bars, initial_cash, costs, start=start)
    benchmark = simulate(
        BuyAndHold(BENCHMARK_SYMBOL),
        {BENCHMARK_SYMBOL: bars[BENCHMARK_SYMBOL]},
        initial_cash,
        costs,
        start=start,
    )
    with database.sessions.begin() as session:
        trials = session.scalar(
            select(func.count())
            .select_from(BacktestRunRecord)
            .where(BacktestRunRecord.strategy_id == strategy_id)
        )
        record = BacktestRunRecord(
            strategy_id=strategy_id,
            strategy_revision=revision
            or resolve_revision(
                session, strategy_id, strategy.name, strategy.params, database.now()
            ),
            strategy=strategy.name,
            params=params_json(strategy.params),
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


def load_history(
    database: ScopedDatabase, symbols: Sequence[str], end: date
) -> dict[str, list[DailyBar]]:
    """Every stored bar through `end` that all the symbols share.

    Backtests and the scheduler both read history here, so a strategy sees
    the same warm-up bars before its first decision on either path.
    """
    bars = {
        symbol: read_daily_bars(database, symbol, DEFAULT_START, end)
        for symbol in symbols
    }
    if not all(bars.values()):
        return bars
    first = max(series[0].bar_date for series in bars.values())
    return {
        symbol: [bar for bar in series if bar.bar_date >= first]
        for symbol, series in bars.items()
    }


def list_backtest_runs(
    database: ScopedDatabase, strategy_id: str | None = None
) -> list[BacktestRun]:
    query = select(BacktestRunRecord).order_by(BacktestRunRecord.id.desc())
    if strategy_id is not None:
        query = query.where(BacktestRunRecord.strategy_id == strategy_id)
    with database.sessions() as session:
        return [_run(record) for record in session.scalars(query)]


def get_backtest_run(database: ScopedDatabase, run_id: int) -> BacktestRun | None:
    with database.sessions() as session:
        record = session.get(BacktestRunRecord, run_id)
        return _run(record) if record is not None else None


def trial_count(database: ScopedDatabase, strategy_id: str) -> int:
    with database.sessions() as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(BacktestRunRecord)
                .where(BacktestRunRecord.strategy_id == strategy_id)
            )
            or 0
        )


def _require_every_stored_session(
    database: ScopedDatabase,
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
        strategy_id=record.strategy_id,
        strategy_revision=record.strategy_revision,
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
