import asyncio
import tempfile
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from sqlalchemy import select, update

from portfolio_mcp import bot_tokens
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.execution import BrokerOrderSnapshot, OrderState
from portfolio_mcp.mandate_runs import MandateRunner
from portfolio_mcp.mandates import MandateService
from portfolio_mcp.order_history import (
    OrderEventActor,
    OrderEventCode,
    OrderEventType,
)
from portfolio_mcp.order_query_store import list_order_events
from portfolio_mcp.portfolio_risk import RiskLimits, breaker
from portfolio_mcp.risk_state import account_snapshot, replace_risk_limits
from portfolio_mcp.schema import (
    DailyAccountValueRecord,
    MandateOrderRecord,
    McpAuthorizationRecord,
    OrderDraftRecord,
    OrderRecord,
)
from portfolio_mcp.trading_service import TradingValidationError
from portfolio_mcp.trading_settings_store import (
    replace_trading_settings,
    trading_settings,
)
from tests.mcp_support import McpTradingContext, setup_mcp_services
from tests.signed_in import OWNER, owner_google
from tests.tenant_support import create_app
from tests.test_server import EXPECTED_TOOLS

NOW = datetime(2026, 9, 11, 15, 0, tzinfo=UTC)
ACCOUNT = "schwab-taxable-demo"
TERMS = {
    "allowed_symbols": ["VTI", "NVDA"],
    "max_position_weight": "0.75",
    "max_daily_notional_usd": "5000",
    "max_daily_orders": 5,
    "max_daily_loss_pct": "3",
    "max_drawdown_pct": "10",
    "market_hours_only": True,
    "enabled": True,
}


def build(tmp_path: Path, now: datetime = NOW, signed_in: bool = False):
    ctx = asyncio.run(setup_mcp_services(tmp_path, now))
    app = create_app(
        provider=ctx.provider,
        database_url=ctx.database_url,
        market_data_provider=ctx.market_data,
        clock=lambda: now,
        draft_service=ctx.drafts,
        submission_service=ctx.submission,
        mcp_auth_service=ctx.authorization,
        google=owner_google(ctx.database_url) if signed_in else None,
        **({"fixture_identity": False} if signed_in else {}),
    )
    seed_value(ctx, date(2026, 9, 9), equity(ctx))
    return ctx, TestClient(app)


def create(client: TestClient, headers=None, **changes) -> dict:
    response = client.post(
        "/api/mandates",
        json={"strategy_id": "momentum", "account_id": ACCOUNT, **TERMS, **changes},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["mandate"]


def run(client: TestClient, mandate_id: str, weights: dict[str, str], run_id="run-1"):
    response = client.post(
        f"/api/mandates/{mandate_id}/runs",
        json={"run_id": run_id, "target_weights": weights},
    )
    assert response.status_code == 200, response.text
    return response.json()["run"]


def draft(ctx: McpTradingContext, quantity: str, symbol="VTI", side="buy"):
    return asyncio.run(
        ctx.drafts.create(
            account_id=ACCOUNT,
            instrument_id="us-etf:VTI" if symbol == "VTI" else "us-equity:NVDA",
            side=side,
            order_type="limit",
            quantity=quantity,
            limit_price="333.36" if symbol == "VTI" else "200.05",
        )
    )


def submit(ctx: McpTradingContext, draft_id: str, mandate_id: str):
    return asyncio.run(ctx.submission.submit_by_mandate(draft_id, mandate_id, "run-1"))


def refused(ctx: McpTradingContext, draft_id: str, mandate_id: str) -> str:
    with pytest.raises(TradingValidationError) as error:
        submit(ctx, draft_id, mandate_id)
    return error.value.code


def seed_value(ctx: McpTradingContext, day: date, value: Decimal) -> None:
    with ctx.database.sessions.begin() as session:
        session.add(
            DailyAccountValueRecord(
                account_id=ACCOUNT,
                snapshot_date=day,
                value=value,
                currency="USD",
                recorded_at=NOW,
            )
        )


def set_prior_close(ctx: McpTradingContext, value: Decimal) -> None:
    seed_value(ctx, date(2026, 9, 10), value)


def submits(ctx: McpTradingContext) -> list[tuple[str, str]]:
    return [call for call in ctx.execution.invocations if call[0] == "submit"]


def equity(ctx: McpTradingContext) -> Decimal:
    snapshot = account_snapshot(ctx.database, ACCOUNT, NOW)
    assert snapshot is not None
    return snapshot.equity


def test_only_the_owner_can_create_change_or_run_a_mandate(tmp_path) -> None:
    ctx, client = build(tmp_path, signed_in=True)
    mandate = create(client, OWNER)
    update = {**TERMS, "max_daily_orders": 9, "version": 1}
    calls = [
        ("GET", "/api/mandates", None),
        ("POST", "/api/mandates", {"strategy_id": "x", "account_id": ACCOUNT, **TERMS}),
        ("GET", f"/api/mandates/{mandate['id']}", None),
        ("PUT", f"/api/mandates/{mandate['id']}", update),
        (
            "POST",
            f"/api/mandates/{mandate['id']}/runs",
            {"run_id": "r", "target_weights": {"VTI": "0.7"}},
        ),
        ("GET", "/api/risk/limits", None),
        (
            "PUT",
            "/api/risk/limits",
            {
                "max_position_weight": "1",
                "max_daily_loss_pct": None,
                "max_drawdown_pct": None,
                "version": 0,
            },
        ),
        (
            "PUT",
            "/api/trading/settings",
            {
                "live_trading_enabled": True,
                "kill_switch_active": False,
                "max_order_shares": "100",
                "max_order_notional_usd": "50000",
                "version": 1,
            },
        ),
    ]
    tokens = [None, "not-a-token"]
    for role in bot_tokens.ROLE_SCOPES:
        issued = client.post(
            "/api/bot-tokens", json={"name": f"{role}-bot", "role": role}, headers=OWNER
        )
        tokens.append(issued.json()["token"])

    for token in tokens:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        for method, path, body in calls:
            response = client.request(method, path, json=body, headers=headers)
            expected = 403 if token and token != "not-a-token" else 401
            assert response.status_code == expected, f"{token} {method} {path}"

    listed = client.get("/api/mandates", headers=OWNER).json()["mandates"]
    assert listed == [mandate]
    assert not submits(ctx)
    changed = client.put(
        f"/api/mandates/{mandate['id']}", json=update, headers=OWNER
    ).json()["mandate"]
    assert (changed["max_daily_orders"], changed["version"]) == (9, 2)
    assert not any(
        word in route
        for _, route in bot_tokens.ROUTE_SCOPES
        for word in ("mandate", "risk")
    )
    assert not any("mandate" in name or "risk" in name for name in EXPECTED_TOOLS)


def test_mandate_validation_and_versioning(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    assert mandate["environment"] == "fixture"

    duplicate = client.post(
        "/api/mandates",
        json={"strategy_id": "momentum", "account_id": ACCOUNT, **TERMS},
    )
    assert duplicate.status_code == 409
    stale = client.put(f"/api/mandates/{mandate['id']}", json={**TERMS, "version": 7})
    assert stale.json()["error"]["code"] == "mandate_conflict"
    missing = client.put("/api/mandates/none", json={**TERMS, "version": 1})
    assert missing.status_code == 404
    for change in (
        {"max_position_weight": "1.01"},
        {"max_position_weight": "0"},
        {"max_daily_loss_pct": "NaN"},
        {"max_drawdown_pct": "101"},
        {"max_daily_notional_usd": "-1"},
        {"max_daily_orders": 0},
        {"allowed_symbols": []},
        {"allowed_symbols": ["vti"]},
        {"enabled": "yes"},
        {"environment": "live"},
    ):
        response = client.post(
            "/api/mandates",
            json={"strategy_id": "other", "account_id": ACCOUNT, **TERMS, **change},
        )
        assert response.status_code == 422, change

    routes = ConnectionStore(ctx.database)
    routes.save_connection("live", "alpaca", "live", "server_env:alpaca", True)
    routes.save_account_route("live-account", "live", "live-1", trade_enabled=True)
    live = client.post(
        "/api/mandates",
        json={"strategy_id": "other", "account_id": "live-account", **TERMS},
    )
    assert live.json()["error"]["code"] == "mandate_environment_unsupported"
    assert len(client.get("/api/mandates").json()["mandates"]) == 1


def test_run_auto_approves_orders_inside_the_mandate(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    total = equity(ctx)

    result = run(client, mandate["id"], {"VTI": "0.90", "NVDA": "0.02", "GLD": "0.05"})

    assert result["breaker"] is None
    assert result["skipped"] == [{"symbol": "GLD", "reason": "symbol_not_allowed"}]
    sell, buy = result["orders"]
    assert (sell["symbol"], sell["side"], sell["state"]) == ("NVDA", "sell", "ACCEPTED")
    assert (buy["symbol"], buy["side"], buy["state"]) == ("VTI", "buy", "ACCEPTED")
    held = Decimal("9") * Decimal("333.36")
    bought = Decimal(buy["quantity"]) * Decimal(buy["limit_price"])
    assert held + bought <= Decimal("0.75") * total
    assert held + bought + Decimal("333.36") > Decimal("0.75") * total

    events = list_order_events(ctx.database, order_id=buy["order_id"]).items
    assert {
        event.actor
        for event in events
        if event.event_type != OrderEventType.DRAFT_CREATED
    } == {OrderEventActor.STRATEGY}
    consumed = next(
        event
        for event in list_order_events(ctx.database, limit=100).items
        if event.event_type == OrderEventType.AUTHORIZATION_CONSUMED
        and event.details.get("run_id") == "run-1"
    )
    assert consumed.details["mandate_id"] == mandate["id"]
    assert consumed.details["mandate_version"] == "1"
    with ctx.database.sessions() as session:
        assert session.scalar(select(McpAuthorizationRecord)) is None

    again = run(client, mandate["id"], {"VTI": "0.90"}, run_id="run-2")
    assert again["orders"] == []


def test_mandate_bounds_refuse_orders_outside_them(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client, max_daily_notional_usd="700", max_daily_orders=2)
    other = create(client, strategy_id="other", allowed_symbols=["NVDA"])

    assert refused(ctx, draft(ctx, "1").id, other["id"]) == "mandate_symbol_not_allowed"
    assert refused(ctx, draft(ctx, "1").id, "missing") == "mandate_not_found"
    over = draft(ctx, "4", "NVDA")
    assert refused(ctx, over.id, mandate["id"]) == "mandate_daily_notional_exceeded"
    failed = list_order_events(ctx.database, draft_id=over.id).items
    assert [
        (event.event_type, event.actor, event.code)
        for event in failed
        if event.event_type != OrderEventType.DRAFT_CREATED
    ] == [
        (
            OrderEventType.AUTHORIZATION_FAILED,
            OrderEventActor.STRATEGY,
            OrderEventCode.MANDATE_REJECTED,
        )
    ]

    first = draft(ctx, "1")
    assert submit(ctx, first.id, mandate["id"]).state == OrderState.ACCEPTED
    assert refused(ctx, first.id, mandate["id"]) == "draft_already_submitted"
    second = draft(ctx, "1", "NVDA")
    assert submit(ctx, second.id, mandate["id"]).state == OrderState.ACCEPTED
    assert refused(ctx, draft(ctx, "1", "NVDA").id, mandate["id"]) == (
        "mandate_daily_orders_exceeded"
    )

    cap = create(client, strategy_id="capped", max_position_weight="0.7")
    assert refused(ctx, draft(ctx, "1").id, cap["id"]) == "position_cap_exceeded"
    disabled = client.put(
        f"/api/mandates/{cap['id']}",
        json={**TERMS, "enabled": False, "version": 1},
    ).json()["mandate"]
    assert refused(ctx, draft(ctx, "1", "NVDA", "sell").id, disabled["id"]) == (
        "mandate_disabled"
    )
    assert (
        client.post(
            f"/api/mandates/{cap['id']}/runs",
            json={"run_id": "r", "target_weights": {"VTI": "0.1"}},
        ).json()["error"]["code"]
        == "mandate_disabled"
    )
    assert len(submits(ctx)) == 2


def test_mandate_is_refused_outside_market_hours(tmp_path) -> None:
    saturday = datetime(2026, 9, 12, 15, 0, tzinfo=UTC)
    ctx, client = build(tmp_path, saturday)
    mandate = create(client)
    anytime = create(client, strategy_id="anytime", market_hours_only=False)
    order = asyncio.run(
        ctx.drafts.create(
            account_id=ACCOUNT,
            instrument_id="us-etf:VTI",
            side="buy",
            order_type="limit",
            quantity="1",
            limit_price="333.36",
        )
    )

    assert refused(ctx, order.id, mandate["id"]) == "mandate_outside_market_hours"
    assert submit(ctx, order.id, anytime["id"]).state == OrderState.ACCEPTED


@pytest.mark.parametrize(
    ("prior_close", "peak", "code"),
    [
        (Decimal("1.04"), None, "daily_loss_limit_reached"),
        (Decimal("1"), Decimal("1.12"), "drawdown_limit_reached"),
    ],
)
def test_breakers_override_the_mandate(tmp_path, prior_close, peak, code) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    total = equity(ctx)
    set_prior_close(ctx, total * prior_close)
    if peak is not None:
        with ctx.database.sessions.begin() as session:
            session.add(
                DailyAccountValueRecord(
                    account_id=ACCOUNT,
                    snapshot_date=date(2026, 8, 3),
                    value=total * peak,
                    currency="USD",
                    recorded_at=NOW,
                )
            )

    result = run(client, mandate["id"], {"VTI": "0.75", "NVDA": "0"})
    assert (result["breaker"], result["orders"]) == (code, [])
    assert refused(ctx, draft(ctx, "1").id, mandate["id"]) == code
    assert refused(ctx, draft(ctx, "1", "NVDA", "sell").id, mandate["id"]) == code
    assert not submits(ctx)


def test_hard_limits_override_every_submission_path(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client, max_position_weight="1")
    order = draft(ctx, "2")
    limits = client.put(
        "/api/risk/limits",
        json={
            "max_position_weight": "0.65",
            "max_daily_loss_pct": "2",
            "max_drawdown_pct": None,
            "version": 0,
        },
    )
    assert limits.json()["limits"]["version"] == 1
    assert (
        client.put(
            "/api/risk/limits",
            json={
                "max_position_weight": "0.65",
                "max_daily_loss_pct": "2",
                "max_drawdown_pct": None,
                "version": 0,
            },
        ).status_code
        == 409
    )

    assert refused(ctx, order.id, mandate["id"]) == "position_cap_exceeded"
    confirmed = client.post(
        f"/api/order-drafts/{order.id}/confirm",
        json={"expected_fingerprint": order.fingerprint, "confirmed": True},
    ).json()["order"]
    assert (confirmed["state"], confirmed["result"]["code"]) == (
        "REJECTED",
        "position_cap_exceeded",
    )
    blocked = client.post(
        "/api/order-drafts",
        json={
            "account_id": ACCOUNT,
            "instrument_id": "us-etf:VTI",
            "side": "buy",
            "order_type": "limit",
            "quantity": "2",
            "limit_price": "333.36",
        },
    )
    assert blocked.json()["error"]["code"] == "position_cap_exceeded"

    set_prior_close(ctx, equity(ctx) * Decimal("1.03"))
    small = client.post(
        "/api/order-drafts",
        json={
            "account_id": ACCOUNT,
            "instrument_id": "us-equity:NVDA",
            "side": "buy",
            "order_type": "limit",
            "quantity": "1",
            "limit_price": "200.05",
        },
    )
    assert small.json()["error"]["code"] == "daily_loss_limit_reached"
    assert not submits(ctx)


def test_buy_that_fits_the_hard_cap_is_not_counted_twice(tmp_path) -> None:
    ctx, client = build(tmp_path)
    total = equity(ctx)
    held = Decimal("9") * Decimal("333.33")
    cap = ((held + Decimal("333.36") * Decimal("1.5")) / total).quantize(
        Decimal("0.0001")
    )
    replace_risk_limits(
        ctx.database,
        max_position_weight=str(cap),
        max_daily_loss_pct=None,
        max_drawdown_pct=None,
        version=0,
    )
    mandate = create(client, max_position_weight="1")

    assert submit(ctx, draft(ctx, "1").id, mandate["id"]).state == OrderState.ACCEPTED
    with pytest.raises(TradingValidationError) as error:
        draft(ctx, "1")
    assert error.value.code == "position_cap_exceeded"


def test_missing_or_old_balances_fail_closed(tmp_path) -> None:
    ctx = asyncio.run(setup_mcp_services(tmp_path, NOW))
    fresh = account_snapshot(ctx.database, ACCOUNT, NOW)
    assert fresh is not None and fresh.day_start_equity is None
    limits = RiskLimits(max_daily_loss_pct=Decimal("3"))
    assert breaker(fresh, limits) == "risk_state_unavailable"
    assert breaker(fresh, RiskLimits(max_drawdown_pct=Decimal("3"))) is None
    assert account_snapshot(ctx.database, ACCOUNT, NOW + timedelta(days=2)) is None


def test_orders_not_yet_in_holdings_are_counted(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    first = run(client, mandate["id"], {"VTI": "0.70", "NVDA": "0"})
    assert [(o["symbol"], o["side"]) for o in first["orders"]] == [
        ("NVDA", "sell"),
        ("VTI", "buy"),
    ]
    assert (
        run(client, mandate["id"], {"VTI": "0.70", "NVDA": "0"}, "run-2")["orders"]
        == []
    )

    snapshot = account_snapshot(ctx.database, ACCOUNT, NOW)
    assert snapshot is not None
    assert snapshot.pending_sells == {"NVDA": Decimal("2")}
    order_id = first["orders"][1]["order_id"]
    bought = snapshot.committed_buys["VTI"]
    with ctx.database.sessions.begin() as session:
        session.execute(
            update(OrderRecord)
            .where(OrderRecord.id == order_id)
            .values(state=OrderState.CANCELED, filled_quantity=Decimal("1"))
        )
    partial = account_snapshot(ctx.database, ACCOUNT, NOW)
    assert partial is not None
    quantity = Decimal(first["orders"][1]["quantity"])
    assert partial.committed_buys["VTI"] == bought / quantity


def test_reserved_buy_counts_until_its_draft_expires(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    with ctx.database.sessions.begin() as session:
        session.add(
            MandateOrderRecord(
                id="pending",
                draft_id=draft(ctx, "1", "NVDA").id,
                mandate_id=mandate["id"],
                mandate_version=1,
                run_id="other",
                symbol="VTI",
                side="buy",
                notional_usd=Decimal("400"),
                trading_date=NOW.date(),
                created_at=NOW,
            )
        )
    assert refused(ctx, draft(ctx, "1").id, mandate["id"]) == "position_cap_exceeded"
    with ctx.database.sessions.begin() as session:
        session.execute(
            update(OrderDraftRecord)
            .where(OrderDraftRecord.symbol == "NVDA")
            .values(expires_at=NOW - timedelta(minutes=1))
        )
    assert submit(ctx, draft(ctx, "1").id, mandate["id"]).state == OrderState.ACCEPTED


def test_open_broker_buy_placed_outside_the_app_counts_toward_the_cap(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    ctx.execution._snapshots_by_broker_id["outside"] = BrokerOrderSnapshot(
        broker_order_id="outside",
        client_order_id=None,
        account_id=ACCOUNT,
        instrument_id="us-etf:VTI",
        side="buy",
        order_type="limit",
        quantity=Decimal("1"),
        limit_price=Decimal("333.36"),
        time_in_force="day",
        submitted_at=NOW,
        state=OrderState.ACCEPTED,
    )
    assert refused(ctx, draft(ctx, "1").id, mandate["id"]) == "position_cap_exceeded"

    ctx.execution._snapshots_by_broker_id["outside"] = replace(
        ctx.execution._snapshots_by_broker_id["outside"],
        order_type="market",
        limit_price=None,
    )
    low = asyncio.run(
        ctx.drafts.create(
            account_id=ACCOUNT,
            instrument_id="us-etf:VTI",
            side="buy",
            order_type="limit",
            quantity="1",
            limit_price="270.00",
        )
    )
    assert refused(ctx, low.id, mandate["id"]) == "position_cap_exceeded"

    ctx.execution._snapshots_by_broker_id["outside"] = replace(
        ctx.execution._snapshots_by_broker_id["outside"], quantity=None
    )
    assert refused(ctx, draft(ctx, "1").id, mandate["id"]) == "risk_state_unavailable"

    del ctx.execution._snapshots_by_broker_id["outside"]
    assert submit(ctx, draft(ctx, "1").id, mandate["id"]).state == OrderState.ACCEPTED
    assert refused(ctx, draft(ctx, "1").id, mandate["id"]) == "position_cap_exceeded"
    assert len(submits(ctx)) == 1

    ctx.submission._open_orders = None
    assert refused(ctx, draft(ctx, "1", "NVDA").id, mandate["id"]) == (
        "risk_state_unavailable"
    )


def test_kill_switch_overrides_the_mandate(tmp_path) -> None:
    ctx, client = build(tmp_path)
    mandate = create(client)
    order = draft(ctx, "1")
    current = trading_settings(ctx.database)
    replace_trading_settings(
        ctx.database,
        live_trading_enabled=True,
        kill_switch_active=True,
        max_order_shares=current.max_order_shares,
        max_order_notional_usd=current.max_order_notional_usd,
        expected_version=current.version,
        updated_at=NOW,
    )

    assert refused(ctx, order.id, mandate["id"]) == "kill_switch_active"
    assert run(client, mandate["id"], {"VTI": "0.75"})["orders"][0]["code"] == (
        "kill_switch_active"
    )
    with ctx.database.sessions() as session:
        assert session.scalar(select(MandateOrderRecord)) is None
    assert not submits(ctx)


vti_weights = st.decimals("0", "0.8", places=3)
nvda_weights = st.decimals("0", "0.2", places=3)
fractions = st.decimals("0.05", "1", places=3)


@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    targets=st.lists(
        st.fixed_dictionaries({"VTI": vti_weights, "NVDA": nvda_weights}),
        min_size=1,
        max_size=3,
    ),
    allowed=st.sets(st.sampled_from(["VTI", "NVDA"]), min_size=1),
    mandate_cap=fractions,
    hard_cap=st.none() | fractions,
    notional=st.decimals("1", "6000", places=2),
    orders=st.integers(1, 4),
)
@example(
    targets=[{"VTI": Decimal("0.8"), "NVDA": Decimal("0")}],
    allowed={"VTI", "NVDA"},
    mandate_cap=Decimal("0.75"),
    hard_cap=None,
    notional=Decimal("6000"),
    orders=2,
)
def test_random_runs_never_leave_the_mandate_or_the_caps(
    targets, allowed, mandate_cap, hard_cap, notional, orders
) -> None:
    with tempfile.TemporaryDirectory() as directory:
        ctx = asyncio.run(setup_mcp_services(Path(directory), NOW))
        seed_value(ctx, date(2026, 9, 9), equity(ctx))
        service = MandateService(ctx.database)
        if hard_cap is not None:
            replace_risk_limits(
                ctx.database,
                max_position_weight=str(hard_cap),
                max_daily_loss_pct=None,
                max_drawdown_pct=None,
                version=0,
            )
        client = TestClient(
            create_app(
                provider=ctx.provider,
                database_url=ctx.database_url,
                market_data_provider=ctx.market_data,
                clock=lambda: NOW,
                draft_service=ctx.drafts,
                submission_service=ctx.submission,
            )
        )
        mandate = create(
            client,
            allowed_symbols=sorted(allowed),
            max_position_weight=str(mandate_cap),
            max_daily_notional_usd=str(notional),
            max_daily_orders=orders,
        )
        before = account_snapshot(ctx.database, ACCOUNT, NOW)
        assert before is not None
        runner = MandateRunner(
            ctx.database,
            service,
            ctx.market_data,
            ctx.drafts,
            ctx.submission,
            lambda: NOW,
        )
        for index, target in enumerate(targets):
            asyncio.run(
                runner.run(
                    mandate["id"],
                    f"run-{index}",
                    {symbol: str(weight) for symbol, weight in target.items()},
                )
            )

        with ctx.database.sessions() as session:
            used = list(session.scalars(select(MandateOrderRecord)))
        assert len(used) <= orders
        assert sum((row.notional_usd for row in used), start=Decimal("0")) <= notional
        assert {row.symbol for row in used} <= allowed
        cap = min(mandate_cap, hard_cap) if hard_cap is not None else mandate_cap
        for symbol in allowed:
            bought = sum(
                (
                    row.notional_usd
                    for row in used
                    if row.symbol == symbol and row.side == "buy"
                ),
                start=Decimal("0"),
            )
            if bought:
                held = before.holdings[symbol] * before.prices[symbol]
                assert held + bought <= cap * before.equity
        if orders == 2 and notional == 6000 and mandate_cap == Decimal("0.75"):
            assert {(row.symbol, row.side) for row in used} == {
                ("NVDA", "sell"),
                ("VTI", "buy"),
            }
        ctx.database.engine.dispose()
