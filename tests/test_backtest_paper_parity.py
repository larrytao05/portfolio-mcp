"""Backtests and the paper desk must make the same decisions on the same bars."""

import asyncio
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import cast

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, delete, select, text

from alembic import command
from portfolio_mcp.backtest import (
    BacktestError,
    Costs,
    decide,
    list_backtest_runs,
    load_history,
    run_backtest,
    simulate,
    trial_count,
)
from portfolio_mcp.backtest.engine import _rebalance
from portfolio_mcp.backtest.strategies import BuyAndHold, MovingAverageTrend
from portfolio_mcp.desk_jobs import DeskJobStore, StrategySchedule
from portfolio_mcp.desk_views import _run
from portfolio_mcp.mandate_runs import MandateRunner
from portfolio_mcp.mandates import MandateError, MandateService
from portfolio_mcp.portfolio_risk import PortfolioSnapshot, RiskLimits, plan_orders
from portfolio_mcp.schema import (
    DailyBarRecord,
    MandateOrderRecord,
    OrderDraftRecord,
    StrategyRevisionRecord,
)
from portfolio_mcp.strategy_revisions import latest_revision
from tests.tenant_support import bind_backfill_owner
from tests.test_backtest import bars, fixture_database
from tests.test_mandates import ACCOUNT, NOW, TERMS
from tests.test_mandates import build as build_desk

WINDOW = 50


@dataclass(frozen=True)
class Trend:
    """Holds each symbol trading above its 50-day average, exits the rest."""

    window: str = str(WINDOW)
    name = "trend"
    symbols = ("QQQ", "TLT")

    @property
    def params(self):
        return {"window": self.window}

    def target_weights(self, view):
        if any(len(view.history(s)) < int(self.window) for s in self.symbols):
            return None
        weights = {}
        for symbol in self.symbols:
            closes = [bar.adjusted_close for bar in view.history(symbol)]
            average = sum(closes[-int(self.window) :]) / int(self.window)
            weights[symbol] = Decimal("0.5") if closes[-1] > average else Decimal(0)
        return weights


def paper_decisions(database, strategy, days):
    """What the scheduler decides before each open: `DeskScheduler._run_strategy`."""
    decisions = []
    for day in days:
        history = load_history(database, sorted(strategy.symbols), day)
        opening = all(weights is None for _, weights in decisions)
        decisions.append(
            (day, decide(strategy, history, len(history["QQQ"]), opening=opening))
        )
    return decisions


def test_backtest_and_paper_desk_decide_the_same_on_the_same_bars(tmp_path):
    database = fixture_database(tmp_path)
    start, end = date(2024, 1, 1), date(2024, 12, 31)
    history = load_history(database, ["QQQ", "SPY", "TLT"], end)

    backtest = simulate(Trend(), history, start=start)

    days = [day for day, _ in backtest.decisions]
    assert days[0] == date(2024, 1, 2) and len(days) == 251
    assert backtest.decisions == tuple(paper_decisions(database, Trend(), days))
    weights = [weights for _, weights in backtest.decisions]
    # Warm-up: the first 2024 decision already has a full 50-day average.
    assert weights[0] is not None
    exits = [w for w in weights if w is not None and Decimal(0) in w.values()]
    assert exits and len({tuple(sorted(w.items())) for w in exits}) > 1


def test_warm_up_bars_are_visible_but_never_traded(tmp_path):
    database = fixture_database(tmp_path)

    run = run_backtest(database, Trend(), date(2024, 1, 1), date(2024, 12, 31))
    cold = run_backtest(database, Trend(), date(2023, 1, 1), date(2024, 12, 31))

    assert (run.start_date, run.sessions) == (date(2024, 1, 2), 252)
    assert run.equity_curve[0][1:] == (Decimal(100_000), Decimal(100_000))
    assert run.trade_count > 0
    # The 2023 sessions are in both fingerprints: they shaped both runs.
    assert run.data_fingerprint == cold.data_fingerprint
    assert cold.start_date == date(2023, 1, 3)


def test_the_window_needs_three_sessions_after_warm_up():
    data = {"AAA": bars("AAA", [(10, 10)] * 6)}

    class Hold:
        name, params, symbols = "hold", {}, ("AAA",)

        def target_weights(self, view):
            return {"AAA": Decimal(1)}

    with pytest.raises(BacktestError, match="at least three sessions"):
        simulate(Hold(), data, start=date(2024, 1, 5))
    result = simulate(Hold(), data, start=date(2024, 1, 4))
    assert [day for day, _ in result.curve][0] == date(2024, 1, 4)
    assert result.trades[0].day == date(2024, 1, 5)


@pytest.mark.parametrize(
    ("targets", "expected"),
    [
        # An explicit zero exits the whole position on both paths.
        (
            {"AAA": Decimal(0), "BBB": Decimal("0.5")},
            [("AAA", "sell", Decimal(10)), ("BBB", "buy", Decimal(100))],
        ),
        # A held symbol left out is left alone on both paths, never sold.
        ({"BBB": Decimal("0.5")}, [("BBB", "buy", Decimal(100))]),
        (
            {"AAA": Decimal("0.1"), "BBB": Decimal(0)},
            [("AAA", "sell", Decimal(5))],
        ),
    ],
)
def test_backtest_fills_match_paper_planner_orders(targets, expected):
    holdings = {"AAA": Decimal(10)}
    prices = {"AAA": Decimal(20), "BBB": Decimal(5)}
    cash = Decimal(800)

    plan = plan_orders(
        PortfolioSnapshot(
            equity=cash + holdings["AAA"] * prices["AAA"],
            day_start_equity=None,
            peak_equity=Decimal(1000),
            holdings=holdings,
            prices=prices,
            committed_buys={},
        ),
        targets,
        RiskLimits(),
    )
    _, trades = _rebalance(
        date(2024, 1, 2),
        targets,
        dict(holdings),
        cash,
        prices,
        Costs(Decimal(0), Decimal(0)),
    )

    paper = [(order.symbol, order.side, order.quantity) for order in plan.orders]
    assert paper == [(t.symbol, t.side, t.quantity) for t in trades] == expected


def test_a_strategy_must_name_every_symbol_it_trades():
    data = {
        "AAA": bars("AAA", [(10, 10)] * 4),
        "BBB": bars("BBB", [(5, 5)] * 4),
    }

    class Forgetful:
        name, params, symbols = "forgetful", {}, ("AAA", "BBB")

        def target_weights(self, view):
            return {"AAA": Decimal(1)}

    with pytest.raises(BacktestError, match="use 0 to exit BBB"):
        simulate(Forgetful(), data)
    with pytest.raises(BacktestError, match="use 0 to exit BBB"):
        decide(Forgetful(), data, 4)


def test_runs_schedules_and_mandates_share_one_strategy_id_and_revision(tmp_path):
    database = fixture_database(tmp_path)
    store = DeskJobStore(database, {"trend": Trend})

    def schedule(window: str) -> dict:
        saved = store.save_schedule(
            StrategySchedule("core", "trend", {"window": window}, "09:45", True)
        )
        assert saved in store.schedules()
        return saved.to_dict()

    window = (date(2024, 1, 1), date(2024, 12, 31))
    first = run_backtest(database, Trend(), *window, strategy_id="core")
    assert (first.strategy_id, first.strategy_revision, first.strategy) == (
        "core",
        1,
        "trend",
    )
    # The schedule for the same code and params is the revision that was tested.
    assert schedule("50")["strategy_revision"] == 1
    assert schedule("20")["strategy_revision"] == 2
    assert schedule("50")["strategy_revision"] == 1

    changed = run_backtest(database, Trend("20"), *window, strategy_id="core")
    other = run_backtest(database, Trend(), *window)
    assert (changed.strategy_revision, changed.trial_number) == (2, 2)
    assert (other.strategy_id, other.strategy_revision, other.trial_number) == (
        "trend",
        1,
        1,
    )
    assert trial_count(database, "core") == 2
    assert [run.id for run in list_backtest_runs(database, "core")] == [
        changed.id,
        first.id,
    ]
    runs = [_run(run) for run in list_backtest_runs(database, "core")]
    assert [(run["strategy_id"], run["strategy_revision"]) for run in runs] == [
        ("core", 2),
        ("core", 1),
    ]


def test_a_schedule_with_default_params_is_the_revision_that_was_tested(tmp_path):
    database = fixture_database(tmp_path)
    store = DeskJobStore(database, {"buy_and_hold": BuyAndHold})
    run = run_backtest(
        database, BuyAndHold(), date(2024, 1, 1), date(2024, 12, 31), strategy_id="hold"
    )
    saved = store.save_schedule(
        StrategySchedule("hold", "buy_and_hold", {}, "09:45", True)
    )
    assert saved.revision == run.strategy_revision == 1


def test_a_symbol_whose_history_starts_inside_the_window_is_refused(tmp_path):
    database = fixture_database(tmp_path)
    with database.sessions.begin() as session:
        session.execute(
            delete(DailyBarRecord).where(
                DailyBarRecord.symbol == "QQQ",
                DailyBarRecord.bar_date < date(2024, 3, 1),
            )
        )
    with pytest.raises(BacktestError, match="no stored bar for 2024-01-02"):
        run_backtest(database, Trend(), date(2024, 1, 1), date(2024, 12, 31))


def test_a_mandate_is_pinned_to_the_revision_it_was_approved_for(tmp_path):
    ctx, client = build_desk(tmp_path)
    schedule = {"strategy": "buy_and_hold", "run_at": "09:45", "active": True}

    def save(symbol: str) -> int:
        response = client.put(
            "/api/strategy-schedules/momentum",
            json={**schedule, "params": {"symbol": symbol}},
        )
        assert response.status_code == 200, response.text
        return response.json()["schedule"]["strategy_revision"]

    def post(**changes):
        return client.post(
            "/api/mandates",
            json={"strategy_id": "momentum", "account_id": ACCOUNT, **TERMS, **changes},
        )

    assert save("VTI") == 1
    assert post(strategy_revision=7).status_code == 422
    mandate = post().json()["mandate"]
    assert mandate["strategy_revision"] == 1
    assert save("NVDA") == 2
    listed = client.get("/api/mandates").json()["mandates"][0]
    assert listed["strategy_revision"] == 1

    repinned = client.put(
        f"/api/mandates/{mandate['id']}",
        json={**TERMS, "version": mandate["version"], "strategy_revision": 2},
    )
    assert repinned.status_code == 200, repinned.text
    assert repinned.json()["mandate"]["strategy_revision"] == 2
    kept = client.put(
        f"/api/mandates/{mandate['id']}", json={**TERMS, "version": 2}
    ).json()["mandate"]
    assert kept["strategy_revision"] == 2
    del ctx


def _pinned_desk(tmp_path):
    """A mandate pinned to revision 1 of a strategy that also has revision 2."""
    ctx, client = build_desk(tmp_path)
    for symbol in ("VTI", "NVDA"):
        saved = client.put(
            "/api/strategy-schedules/momentum",
            json={
                "strategy": "buy_and_hold",
                "params": {"symbol": symbol},
                "run_at": "09:45",
                "active": False,
            },
        )
        assert saved.status_code == 200, saved.text
    created = client.post(
        "/api/mandates",
        json={
            "strategy_id": "momentum",
            "account_id": ACCOUNT,
            **TERMS,
            "strategy_revision": 1,
        },
    )
    assert created.status_code == 200, created.text
    return ctx, client, created.json()["mandate"]


def _repin(client, mandate: dict, revision: int) -> None:
    response = client.put(
        f"/api/mandates/{mandate['id']}",
        json={**TERMS, "version": mandate["version"], "strategy_revision": revision},
    )
    assert response.status_code == 200, response.text


def test_a_repin_during_a_run_refuses_orders_from_the_old_revision(tmp_path):
    ctx, client, mandate = _pinned_desk(tmp_path)
    runner = MandateRunner(
        ctx.database,
        MandateService(ctx.database),
        ctx.market_data,
        ctx.drafts,
        ctx.submission,
        lambda: NOW,
    )
    create_draft = ctx.drafts.create

    async def repin_then_draft(**order):
        # The owner re-pins after the run read the mandate, before it submits.
        _repin(client, mandate, 2)
        return await create_draft(**order)

    ctx.drafts.create = repin_then_draft
    result = asyncio.run(
        runner.run(mandate["id"], "run-1", {"VTI": "0.90", "NVDA": "0.02"}, 1)
    )

    orders = cast(list[dict[str, object]], result["orders"])
    assert [order["code"] for order in orders] == ["mandate_revision_changed"]
    assert [call for call in ctx.execution.invocations if call[0] == "submit"] == []
    with ctx.database.sessions() as session:
        assert session.scalar(select(MandateOrderRecord)) is None


def test_a_run_of_another_revision_is_refused_before_any_draft(tmp_path):
    ctx, client, mandate = _pinned_desk(tmp_path)
    runner = MandateRunner(
        ctx.database,
        MandateService(ctx.database),
        ctx.market_data,
        ctx.drafts,
        ctx.submission,
        lambda: NOW,
    )
    with pytest.raises(MandateError) as error:
        asyncio.run(runner.run(mandate["id"], "run-1", {"VTI": "0.90"}, 2))
    assert error.value.code == "mandate_revision_changed"
    with ctx.database.sessions() as session:
        assert session.scalar(select(OrderDraftRecord)) is None
    del client


def test_a_schedule_names_the_revision_it_runs(tmp_path):
    ctx, client, _ = _pinned_desk(tmp_path)

    def put(**body):
        return client.put(
            "/api/strategy-schedules/momentum",
            json={"run_at": "10:15", "active": False, **body},
        )

    assert (
        client.get("/api/strategy-schedules").json()["schedules"][0][
            "strategy_revision"
        ]
        == 2
    )
    pinned = put(strategy_revision=1)
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["schedule"] == {
        "strategy_id": "momentum",
        "strategy_revision": 1,
        "strategy": "buy_and_hold",
        "params": {"symbol": "VTI"},
        "run_at": "10:15",
        "active": False,
    }
    # Changing only the switch keeps the named revision.
    kept = put(strategy_revision=1, active=True).json()["schedule"]
    assert (kept["strategy_revision"], kept["active"]) == (1, True)
    for body in (
        {"strategy_revision": 9},
        {"strategy_revision": 0},
        {"strategy_revision": 2, "params": {"symbol": "VTI"}},
        {"strategy_revision": 2, "strategy": "trend"},
        {},
    ):
        assert put(**body).status_code == 422, body
    assert kept in client.get("/api/strategy-schedules").json()["schedules"]
    with ctx.database.sessions() as session:
        assert latest_revision(session, "momentum") == 2
    # A revision stored before defaults were recorded is pinned as it is, not copied.
    with ctx.database.sessions.begin() as session:
        session.add(
            StrategyRevisionRecord(
                strategy_id="legacy",
                revision=1,
                strategy="moving_average_trend",
                params_json="{}",
                created_at=ctx.database.now(),
            )
        )
    legacy = client.put(
        "/api/strategy-schedules/legacy",
        json={"strategy_revision": 1, "run_at": "10:15", "active": False},
    )
    assert legacy.status_code == 200, legacy.text
    with ctx.database.sessions() as session:
        assert latest_revision(session, "legacy") == 1
    # The dashboard picks from every saved revision, newest first.
    listed = client.get("/api/strategies").json()["strategies"]
    momentum = next(item for item in listed if item["id"] == "momentum")
    assert [
        (saved["revision"], saved["strategy"], saved["params"])
        for saved in momentum["strategy_revisions"]
    ] == [
        (2, "buy_and_hold", {"symbol": "NVDA"}),
        (1, "buy_and_hold", {"symbol": "VTI"}),
    ]


def test_migration_gives_existing_rows_their_strategy_id_and_revision(
    tmp_path, monkeypatch
):
    url = f"sqlite:///{tmp_path / 'upgrade.sqlite'}"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "20261210_0025")
    engine = create_engine(url)
    at = "2026-12-01T00:00:00+00:00"
    run = (
        "INSERT INTO backtest_runs (strategy, params, trial_number, holdout, "
        "start_date, end_date, sessions, initial_cash, fee_bps, slippage_bps, "
        "trade_count, final_equity, total_return, annual_return, max_drawdown, "
        "turnover, benchmark_symbol, benchmark_final_equity, "
        "benchmark_total_return, benchmark_annual_return, benchmark_max_drawdown, "
        "benchmark_turnover, data_fingerprint, equity_curve, created_at) VALUES "
        "('buy_and_hold', :params, :trial, 0, '2024-01-02', '2024-12-31', 252, "
        "'1', '0', '0', 1, '1', '0', '0', '0', '0', 'SPY', '1', '0', '0', '0', "
        f"'0', 'f', '[]', '{at}')"
    )
    mandate = (
        "INSERT INTO strategy_mandates VALUES (:id, :strategy_id, 'acct', 'paper', "
        f"'[]', '1', '1', 1, '1', '1', 1, 1, '{at}', '{at}', 1)"
    )
    with engine.begin() as connection:
        for trial, symbol in enumerate(("SPY", "QQQ", "SPY"), start=1):
            connection.execute(
                text(run), {"params": f'{{"symbol": "{symbol}"}}', "trial": trial}
            )
        connection.execute(
            text(
                "INSERT INTO strategy_schedules VALUES "
                f"('core', 'buy_and_hold', '{{\"symbol\": \"VTI\"}}', '09:45', 1, "
                f"'{at}')"
            )
        )
        connection.execute(text(mandate), {"id": "m1", "strategy_id": "core"})
        connection.execute(text(mandate), {"id": "m2", "strategy_id": "unscheduled"})

    bind_backfill_owner(config, monkeypatch)
    command.upgrade(config, "head")

    with engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT strategy_id, strategy_revision, trial_number "
                "FROM backtest_runs ORDER BY id"
            )
        ).all() == [
            ("buy_and_hold", 1, 1),
            ("buy_and_hold", 2, 2),
            ("buy_and_hold", 1, 3),
        ]
        assert connection.execute(
            text(
                "SELECT strategy_id, revision, params_json FROM strategy_revisions "
                "ORDER BY strategy_id, revision"
            )
        ).all() == [
            ("buy_and_hold", 1, '{"symbol": "SPY"}'),
            ("buy_and_hold", 2, '{"symbol": "QQQ"}'),
            ("core", 1, '{"symbol": "VTI"}'),
        ]
        assert (
            connection.execute(
                text("SELECT strategy_revision FROM strategy_schedules")
            ).scalar()
            == 1
        )
        assert connection.execute(
            text("SELECT id, strategy_revision FROM strategy_mandates ORDER BY id")
        ).all() == [("m1", 1), ("m2", None)]
    # Trials counted under a second id collide once they are per factory again.
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE backtest_runs SET strategy_id = 'core', trial_number = 1 "
                "WHERE id = 3"
            )
        )
    command.downgrade(config, "20261210_0025")
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT trial_number FROM backtest_runs ORDER BY id")
        ).all() == [(1,), (2,), (3,)]
    bind_backfill_owner(config, monkeypatch)
    command.upgrade(config, "head")
    engine.dispose()


def test_a_strategy_that_holds_between_signals_opens_the_same_on_both_paths(tmp_path):
    database = fixture_database(tmp_path)
    strategy = MovingAverageTrend("QQQ,TLT", "50")
    history = load_history(database, ["QQQ", "SPY", "TLT"], date(2024, 12, 31))

    backtest = simulate(strategy, history, start=date(2024, 3, 13))

    days = [day for day, _ in backtest.decisions]
    assert backtest.decisions[0][1] is not None
    assert backtest.decisions[1][1] is None
    assert backtest.decisions == tuple(paper_decisions(database, strategy, days))
