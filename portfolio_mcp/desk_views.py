from collections import defaultdict
from datetime import date
from decimal import Decimal

from fastapi import FastAPI, HTTPException, Query
from sqlalchemy import select

from portfolio_mcp.backtest import BacktestRun, Metrics, list_backtest_runs
from portfolio_mcp.backtest.runs import get_backtest_run
from portfolio_mcp.database import Database
from portfolio_mcp.mandates import MandateService
from portfolio_mcp.schema import (
    AccountRecord,
    AccountRouteRecord,
    ConnectionRecord,
    DailyAccountValueRecord,
    OrderDraftRecord,
    OrderRecord,
)

_PERCENT = Decimal("0.01")
_BPS = Decimal("0.1")
_CENT = Decimal("0.01")
# Paper and live are always reported, so the page can say which one is empty.
_ENVIRONMENTS = ("paper", "live")


def _percent(fraction: Decimal) -> str:
    return str((fraction * 100).quantize(_PERCENT))


def _metrics(metrics: Metrics) -> dict[str, object]:
    return {
        "final_equity": str(metrics.final_equity.quantize(_CENT)),
        "total_return_pct": _percent(metrics.total_return),
        "annual_return_pct": _percent(metrics.annual_return),
        "max_drawdown_pct": _percent(metrics.max_drawdown),
        "sharpe": (
            str(metrics.sharpe.quantize(_PERCENT))
            if metrics.sharpe is not None
            else None
        ),
        "turnover": str(metrics.turnover.quantize(_PERCENT)),
    }


def _run(run: BacktestRun, *, curve: bool = False) -> dict[str, object]:
    result: dict[str, object] = {
        "id": run.id,
        "strategy_id": run.strategy_id,
        "strategy_revision": run.strategy_revision,
        "strategy": run.strategy,
        "params": dict(run.params),
        "trial_number": run.trial_number,
        "holdout": run.holdout,
        "start_date": run.start_date.isoformat(),
        "end_date": run.end_date.isoformat(),
        "sessions": run.sessions,
        "initial_cash": str(run.initial_cash.quantize(_CENT)),
        "fee_bps": str(run.fee_bps),
        "slippage_bps": str(run.slippage_bps),
        "trade_count": run.trade_count,
        "metrics": _metrics(run.metrics),
        "benchmark_symbol": run.benchmark_symbol,
        "benchmark": _metrics(run.benchmark),
        "excess_return_pct": _percent(
            run.metrics.total_return - run.benchmark.total_return
        ),
        "created_at": run.created_at.isoformat(),
    }
    if curve:
        result["equity_curve"] = [
            {"date": day.isoformat(), "strategy": str(equity), "benchmark": str(other)}
            for day, equity, other in run.equity_curve
        ]
    return result


def _strategies(database: Database, mandates: MandateService) -> list[dict]:
    with database.sessions() as session:
        labels = {
            row.id: row.label
            for row in session.execute(select(AccountRecord.id, AccountRecord.label))
        }
    strategies: dict[str, dict] = {}

    def strategy(strategy_id: str) -> dict:
        return strategies.setdefault(
            strategy_id,
            {
                "id": strategy_id,
                "mandates": [],
                "backtest_run_count": 0,
                "latest_backtest_at": None,
            },
        )

    for mandate in mandates.list():
        strategy(mandate.strategy_id)["mandates"].append(
            {**mandate.to_dict(), "account_label": labels.get(mandate.account_id)}
        )
    for run in list_backtest_runs(database):
        entry = strategy(run.strategy_id)
        entry["backtest_run_count"] += 1
        entry["latest_backtest_at"] = (
            entry["latest_backtest_at"] or run.created_at.isoformat()
        )
    return sorted(strategies.values(), key=lambda entry: entry["id"])


def _slippage(session, account_ids: set[str]) -> dict[str, object]:
    """Fill price against the quote the draft was priced on; positive is a cost."""
    rows = session.execute(
        select(OrderRecord, OrderDraftRecord.quote_last_price)
        .join(OrderDraftRecord, OrderDraftRecord.id == OrderRecord.draft_id)
        .where(OrderRecord.account_id.in_(account_ids))
    )
    cost = Decimal(0)
    reference_notional = Decimal(0)
    orders = 0
    for order, quote in rows:
        fill, quantity = order.average_fill_price, order.filled_quantity
        if not all(
            value is not None and value.is_finite() and value > 0
            for value in (fill, quantity, quote)
        ):
            continue
        sign = Decimal(-1) if order.side == "sell" else Decimal(1)
        cost += sign * (fill - quote) * quantity
        reference_notional += quote * quantity
        orders += 1
    if not orders:
        return {"filled_orders": 0, "cost": None, "average_bps": None}
    return {
        "filled_orders": orders,
        "cost": str(cost.quantize(_CENT)),
        "average_bps": str((cost / reference_notional * 10_000).quantize(_BPS)),
    }


def _performance(database: Database) -> list[dict[str, object]]:
    with database.sessions() as session:
        accounts = session.execute(
            select(
                AccountRecord.id,
                AccountRecord.label,
                AccountRecord.currency,
                ConnectionRecord.environment,
            )
            .join(AccountRouteRecord, AccountRouteRecord.account_id == AccountRecord.id)
            .join(
                ConnectionRecord,
                ConnectionRecord.id == AccountRouteRecord.connection_id,
            )
            .where(
                AccountRouteRecord.included.is_(True),
                ConnectionRecord.active.is_(True),
            )
            .order_by(AccountRecord.label, AccountRecord.id)
        ).all()
        groups: dict[tuple[str, str], list] = defaultdict(list)
        for account in accounts:
            groups[(account.environment, account.currency)].append(account)
        for environment in _ENVIRONMENTS:
            if not any(key[0] == environment for key in groups):
                groups[(environment, "USD")] = []
        values = session.execute(
            select(
                DailyAccountValueRecord.account_id,
                DailyAccountValueRecord.snapshot_date,
                DailyAccountValueRecord.value,
            ).order_by(DailyAccountValueRecord.snapshot_date)
        ).all()
        order = {name: index for index, name in enumerate(_ENVIRONMENTS)}
        return [
            _environment(
                session, environment, currency, groups[environment, currency], values
            )
            for environment, currency in sorted(
                groups, key=lambda key: (order.get(key[0], len(order)), key)
            )
        ]


def _environment(session, environment, currency, accounts, values) -> dict[str, object]:
    ids = {account.id for account in accounts}
    by_date: dict[date, dict[str, Decimal]] = defaultdict(dict)
    for account_id, snapshot_date, value in values:
        if account_id in ids:
            by_date[snapshot_date][account_id] = value
    # An account that never recorded a value (no priced holdings) holds no day back.
    reporting = {account_id for recorded in by_date.values() for account_id in recorded}
    peak: Decimal | None = None
    max_drawdown = Decimal(0)
    points = []
    for snapshot_date, recorded in by_date.items():
        complete = set(recorded) == reporting
        equity = sum(recorded.values(), start=Decimal(0))
        drawdown = None
        if complete and equity.is_finite() and (peak is not None or equity > 0):
            peak = equity if peak is None else max(peak, equity)
            drawdown = (peak - equity) / peak
            max_drawdown = max(max_drawdown, drawdown)
        points.append(
            {
                "date": snapshot_date.isoformat(),
                "equity": str(equity.quantize(_CENT)),
                "drawdown_pct": _percent(drawdown) if drawdown is not None else None,
                "is_complete": complete,
            }
        )
    measured = [point for point in points if point["drawdown_pct"] is not None]
    return {
        "environment": environment,
        "currency": currency,
        "accounts": [
            {"id": account.id, "label": account.label} for account in accounts
        ],
        "points": points,
        "latest_equity": measured[-1]["equity"] if measured else None,
        "peak_equity": str(peak.quantize(_CENT)) if peak is not None else None,
        "current_drawdown_pct": measured[-1]["drawdown_pct"] if measured else None,
        "max_drawdown_pct": _percent(max_drawdown) if measured else None,
        "slippage": _slippage(session, ids),
    }


def register_desk_view_routes(
    app: FastAPI, database: Database, mandates: MandateService
) -> None:
    """Owner-only reads: none is in the bot-token allowlist."""

    @app.get("/api/strategies")
    async def list_strategies() -> dict[str, object]:
        return {"strategies": _strategies(database, mandates)}

    @app.get("/api/backtest-runs")
    async def backtest_runs(
        strategy: str | None = Query(default=None, min_length=1, max_length=64),
    ) -> dict[str, object]:
        return {"runs": [_run(run) for run in list_backtest_runs(database, strategy)]}

    @app.get("/api/backtest-runs/{run_id}")
    async def backtest_run(run_id: int) -> dict[str, object]:
        run = get_backtest_run(database, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Backtest run not found")
        return {"run": _run(run, curve=True)}

    @app.get("/api/performance")
    async def performance() -> dict[str, object]:
        return {"environments": _performance(database)}
