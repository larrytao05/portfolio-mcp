import asyncio
import sys
from dataclasses import replace
from decimal import Decimal

import pytest

from portfolio_mcp.mandate_runs import _pilot_orders
from portfolio_mcp.pilot_schedules import PilotScheduleStore, pilot_order_permitted
from portfolio_mcp.portfolio_risk import PlannedOrder
from portfolio_mcp.trading_safety import (
    TradeIntent,
    TradingGuard,
    TradingSettingsService,
    pilot_submission,
)
from tests.tenant_support import owner_database
from tests.test_verification_skill import SCRIPTS, load_helper

sys.path.insert(0, str(SCRIPTS))
pilot = load_helper("verify_pilot_schedule")


def test_replayed_pilot_passes_every_check(tmp_path) -> None:
    failed = [name for name, ok, _ in pilot.check(tmp_path) if not ok]
    assert failed == []


@pytest.mark.parametrize(
    "symbol, side, quantity, notional",
    [
        ("SPY", "sell", "1", "600"),
        ("NVDA", "buy", "1", "200"),
        ("SPY", "buy", "2", "900"),
        ("SPY", "buy", "1", "1000.01"),
        ("SPY", "buy", "1", None),
    ],
)
def test_only_one_spy_share_within_1000_is_a_pilot_order(
    symbol, side, quantity, notional
) -> None:
    assert pilot_order_permitted("SPY", "buy", Decimal(1), Decimal(1000))
    assert not pilot_order_permitted(
        symbol, side, Decimal(quantity), Decimal(notional) if notional else None
    )


def test_a_pilot_plan_is_cut_to_one_share_and_refuses_sells_and_extras() -> None:
    price = Decimal(600)
    orders, refused = _pilot_orders(
        [
            PlannedOrder("SPY", "sell", Decimal(3), price),
            PlannedOrder("NVDA", "buy", Decimal(1), Decimal(200)),
            PlannedOrder("SPY", "buy", Decimal(4), price),
            PlannedOrder("SPY", "buy", Decimal(1), price),
        ]
    )
    assert orders == (PlannedOrder("SPY", "buy", Decimal(1), price),)
    assert refused == [
        ("SPY", "pilot_order_not_permitted"),
        ("NVDA", "pilot_order_not_permitted"),
        ("SPY", "pilot_order_not_permitted"),
    ]
    assert _pilot_orders([PlannedOrder("SPY", "buy", Decimal(1), Decimal(1001))]) == (
        (),
        [("SPY", "pilot_order_not_permitted")],
    )


def test_the_mandate_cannot_be_run_by_hand_around_the_pilot(tmp_path) -> None:
    desk = pilot.Desk(tmp_path)
    desk.clock.set(pilot.DAY, "09:45")
    run = desk.client.post(
        f"/api/mandates/{desk.mandates[pilot.PILOT]['id']}/runs",
        json={"run_id": "by-hand", "target_weights": {"SPY": "0.5"}},
        headers=pilot.OWNER,
    ).json()["run"]
    assert [order["code"] for order in run["orders"]] == ["pilot_only"]
    assert desk.submits == []
    assert desk.pilot()["attempted_at"] is None


def test_provider_checks_inside_the_pilot_submission_see_the_pilot(tmp_path) -> None:
    desk = pilot.Desk(tmp_path)
    desk.tick(pilot.DAY)
    database = owner_database(f"sqlite:///{tmp_path / 'desk.sqlite'}", desk.clock)
    guard = TradingGuard(database, TradingSettingsService(database, desk.clock))
    schedule = PilotScheduleStore(database).get(pilot.PILOT)
    assert schedule is not None and schedule.draft_id is not None
    price = Decimal(600)
    intent = TradeIntent(
        pilot.ACCOUNT, "SPY", "equity_etf", "buy", "market", Decimal(1), None,
        price, price, None,
    )  # fmt: skip

    def codes(checked: TradeIntent) -> set[str]:
        return {violation.code for violation in guard.evaluate(checked).violations}

    blocked = {"pilot_only", "pilot_order_not_permitted"}
    assert "pilot_only" in codes(intent)
    with pilot_submission(pilot.PILOT, schedule.draft_id):
        assert not codes(intent) & blocked
        assert not asyncio.run(asyncio.to_thread(codes, intent)) & blocked
        two = replace(intent, quantity=Decimal(2))
        assert "pilot_order_not_permitted" in codes(two)
    with pilot_submission(pilot.PILOT, "another-draft"):
        assert "pilot_order_not_permitted" in codes(intent)
    assert "pilot_only" in codes(intent)
