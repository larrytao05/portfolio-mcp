from datetime import date
from decimal import Decimal

from sqlalchemy import update

from portfolio_mcp import bot_tokens
from portfolio_mcp.backtest import STRATEGIES, BuyAndHold, run_backtest
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.execution import OrderState
from portfolio_mcp.price_store import read_bars_csv, sync_universe, upsert_daily_bars
from portfolio_mcp.schema import (
    AccountRouteRecord,
    DailyAccountValueRecord,
    OrderDraftRecord,
    OrderRecord,
)
from tests.test_backtest import FIXTURE
from tests.test_mandates import ACCOUNT, NOW, OWNER, build, create, draft, submit

ROUTES = [
    "/api/strategies",
    "/api/backtest-runs",
    "/api/backtest-runs/1",
    "/api/performance",
]


def backtest(ctx):
    sync_universe(ctx.database)
    upsert_daily_bars(
        ctx.database,
        "SPY",
        [bar for bar in read_bars_csv(FIXTURE) if bar.symbol == "SPY"],
    )
    return run_backtest(
        ctx.database, BuyAndHold("SPY"), date(2023, 1, 1), date(2024, 12, 31)
    )


def environment(client, name):
    groups = client.get("/api/performance").json()["environments"]
    return next(group for group in groups if group["environment"] == name)


def test_views_are_empty_before_any_desk_data_exists(tmp_path) -> None:
    ctx, client = build(tmp_path)
    with ctx.database.sessions.begin() as session:
        session.query(DailyAccountValueRecord).delete()

    listed = client.get("/api/strategies").json()["strategies"]
    assert [entry["id"] for entry in listed] == sorted(STRATEGIES)
    assert all(entry["shipped"] and not entry["mandates"] for entry in listed)
    assert client.get("/api/backtest-runs").json() == {"runs": []}
    assert client.get("/api/backtest-runs/1").status_code == 404
    groups = client.get("/api/performance").json()["environments"]
    assert [group["environment"] for group in groups] == ["paper", "live", "fixture"]
    for group in groups:
        assert group["points"] == []
        assert group["latest_equity"] is None
        assert group["max_drawdown_pct"] is None
        assert group["slippage"] == {
            "filled_orders": 0,
            "cost": None,
            "average_bps": None,
        }
    assert groups[0]["accounts"] == [] and groups[1]["accounts"] == []


def test_strategies_join_mandates_and_backtest_runs(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    run = backtest(ctx)

    strategies = client.get("/api/strategies").json()["strategies"]
    assert [entry["id"] for entry in strategies] == [
        "buy_and_hold",
        "momentum",
        "moving_average_trend",
    ]
    assert strategies[0]["mandates"] == []
    assert strategies[0]["backtest_run_count"] == 1
    assert (strategies[1]["shipped"], strategies[1]["params"]) == (False, [])
    assert strategies[1]["backtest_run_count"] == 0
    assert strategies[1]["latest_backtest_at"] is None
    listed = strategies[1]["mandates"][0]
    assert listed["account_label"]
    assert {key: listed[key] for key in mandate} == mandate

    runs = client.get("/api/backtest-runs", params={"strategy": "buy_and_hold"})
    summary = runs.json()["runs"][0]
    assert "equity_curve" not in summary
    assert summary["metrics"]["total_return_pct"] == "57.17"
    assert summary["metrics"]["final_equity"] == "157173.05"
    assert summary["benchmark_symbol"] == "SPY"
    assert summary["excess_return_pct"] == "0.00"
    assert (summary["fee_bps"], summary["slippage_bps"]) == ("1", "5")
    assert client.get("/api/backtest-runs", params={"strategy": "momentum"}).json() == {
        "runs": []
    }

    detail = client.get(f"/api/backtest-runs/{run.id}").json()["run"]
    assert detail["equity_curve"][0] == {
        "date": "2023-01-03",
        "strategy": "100000.00",
        "benchmark": "100000.00",
    }
    assert len(detail["equity_curve"]) == 502


def test_performance_keeps_environments_apart_and_measures_drawdown(tmp_path) -> None:
    ctx, client = build(tmp_path)
    routes = ConnectionStore(ctx.database)
    routes.save_connection("paper", "alpaca", "paper", "paper", True)
    other = next(
        route.account_id
        for route in routes.account_routes()
        if route.account_id != ACCOUNT
    )
    with ctx.database.sessions.begin() as session:
        session.execute(
            update(AccountRouteRecord)
            .where(AccountRouteRecord.account_id == other)
            .values(connection_id="paper")
        )
    with ctx.database.sessions.begin() as session:
        session.query(DailyAccountValueRecord).delete()
        for account, day, value in [
            (other, 1, "1000"),
            (other, 2, "900"),
            (other, 3, "1100"),
            (other, 4, "0"),
            (ACCOUNT, 1, "5000"),
        ]:
            session.add(
                DailyAccountValueRecord(
                    account_id=account,
                    snapshot_date=date(2026, 9, day),
                    value=Decimal(value),
                    currency="USD",
                    recorded_at=NOW,
                )
            )

    paper = environment(client, "paper")
    assert [account["id"] for account in paper["accounts"]] == [other]
    assert [(point["equity"], point["drawdown_pct"]) for point in paper["points"]] == [
        ("1000.00", "0.00"),
        ("900.00", "10.00"),
        ("1100.00", "0.00"),
        ("0.00", "100.00"),
    ]
    assert paper["latest_equity"] == "0.00"
    assert paper["peak_equity"] == "1100.00"
    assert paper["max_drawdown_pct"] == "100.00"
    assert environment(client, "live")["points"] == []
    assert other not in [
        account["id"] for account in environment(client, "fixture")["accounts"]
    ]

    with ctx.database.sessions.begin() as session:
        session.execute(
            update(AccountRouteRecord)
            .where(AccountRouteRecord.account_id == other)
            .values(included=False)
        )
    hidden = environment(client, "paper")
    assert hidden["accounts"] == [] and hidden["points"] == []


def test_a_day_missing_an_account_is_not_complete(tmp_path) -> None:
    ctx, client = build(tmp_path)
    accounts = [
        route.account_id for route in ConnectionStore(ctx.database).account_routes()
    ]
    assert len(accounts) > 1
    with ctx.database.sessions.begin() as session:
        session.query(DailyAccountValueRecord).delete()
        for account, day in [(accounts[0], 1), *((a, 2) for a in accounts)]:
            session.add(
                DailyAccountValueRecord(
                    account_id=account,
                    snapshot_date=date(2026, 9, day),
                    value=Decimal("1000"),
                    currency="USD",
                    recorded_at=NOW,
                )
            )

    points = environment(client, "fixture")["points"]
    assert [point["is_complete"] for point in points] == [False, True]
    assert points[0]["drawdown_pct"] is None

    with ctx.database.sessions.begin() as session:
        session.query(DailyAccountValueRecord).filter(
            DailyAccountValueRecord.account_id != accounts[0]
        ).delete()
    points = environment(client, "fixture")["points"]
    assert [point["is_complete"] for point in points] == [True, True]


def test_slippage_compares_fills_with_the_drafted_quote_even_after_cancel(
    tmp_path,
) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    order = submit(ctx, draft(ctx, "1").id, mandate["id"])
    with ctx.database.sessions.begin() as session:
        session.execute(
            update(OrderDraftRecord).values(quote_last_price=Decimal("100"))
        )
        session.execute(
            update(OrderRecord)
            .where(OrderRecord.id == order.id)
            .values(
                state=OrderState.CANCELED,
                filled_quantity=Decimal("1"),
                average_fill_price=Decimal("100.50"),
            )
        )

    assert environment(client, "fixture")["slippage"] == {
        "filled_orders": 1,
        "cost": "0.50",
        "average_bps": "50.0",
    }


def test_bot_tokens_cannot_read_the_desk_views(tmp_path) -> None:
    _, client = build(tmp_path, owner_token="owner-test-token")
    for role in bot_tokens.ROLE_SCOPES:
        token = client.post(
            "/api/bot-tokens", json={"name": f"{role}-bot", "role": role}, headers=OWNER
        ).json()["token"]
        for path in ROUTES:
            response = client.get(path, headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 403, f"{role} {path}"
    for path in ROUTES:
        assert client.get(path).status_code == 401
        assert client.get(path, headers=OWNER).status_code in (200, 404)
    assert not any(
        word in route
        for _, route in bot_tokens.ROUTE_SCOPES
        for word in ("strateg", "backtest", "performance", "mandate")
    )
