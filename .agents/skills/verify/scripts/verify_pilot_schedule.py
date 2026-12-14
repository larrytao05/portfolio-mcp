#!/usr/bin/env python3
"""Replay the one-time SPY paper pilot on a fake clock and broker."""

import shutil
import sys
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

from fastapi.testclient import TestClient  # noqa: E402
from verify_desk_jobs import (  # noqa: E402
    ACCOUNT,
    CRON,
    DAY,
    PREVIOUS,
    Crashing,
    FakeAlpacaCalendar,
    FakeClock,
    FixedWeights,
    mandate,
)

from portfolio_mcp.api.app import create_app  # noqa: E402
from portfolio_mcp.connection_store import ConnectionStore  # noqa: E402
from portfolio_mcp.database import Database  # noqa: E402
from portfolio_mcp.desk_preferences import DeskPreferenceStore  # noqa: E402
from portfolio_mcp.execution import FixtureExecutionProvider  # noqa: E402
from portfolio_mcp.fixtures import (  # noqa: E402
    FixtureMarketDataProvider,
    FixturePortfolioProvider,
)
from portfolio_mcp.market_calendar import AlpacaMarketCalendar  # noqa: E402
from portfolio_mcp.models import Instrument  # noqa: E402
from portfolio_mcp.price_store import DailyBar  # noqa: E402
from portfolio_mcp.risk_state import account_snapshot  # noqa: E402
from portfolio_mcp.schema import DailyAccountValueRecord  # noqa: E402
from portfolio_mcp.tenancy import fixture_owner  # noqa: E402
from portfolio_mcp.trading_service import fixture_submission_validator  # noqa: E402

PILOT = "spy-paper-pilot"
NEXT = date(2026, 9, 14)
OWNER = {}


class SpyMarketData(FixtureMarketDataProvider):
    """The fixture quotes plus SPY at a chosen ask."""

    def __init__(self, clock: FakeClock, ask: str) -> None:
        super().__init__()
        self._clock = clock
        self._instruments["us-etf:SPY"] = Instrument(
            id="us-etf:SPY",
            symbol="SPY",
            name="SPDR S&P 500 ETF Trust",
            asset_class="equity_etf",
            exchange="NYSE Arca",
            currency="USD",
        )
        self._prices["us-etf:SPY"] = (Decimal(ask), Decimal(ask), Decimal(ask))

    @property
    def observed_at(self):  # type: ignore[override]
        return self._clock()


class RecordingBroker(FixtureExecutionProvider):
    """The fixture broker, keeping every order it is asked to place."""

    def __init__(self, **options) -> None:
        super().__init__(**options)
        self.orders: list[tuple[str, str, str]] = []

    async def submit_order(self, command):
        self.orders.append((command.symbol, command.side, str(command.quantity)))
        return await super().submit_order(command)


class Bars:
    """Every symbol has a bar for each weekday asked for."""

    def get_daily_bars(self, symbols, start, end):
        days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
        return {
            symbol: [
                DailyBar(
                    symbol, day, *(Decimal(100),) * 4, 1_000_000, Decimal(100), "replay"
                )
                for day in days
                if day.weekday() < 5
            ]
            for symbol in symbols
        }


class Desk:
    """A scratch desk: the pilot strategy and an unrelated enabled VTI mandate."""

    def __init__(
        self,
        scratch: Path,
        *,
        ask: str = "600",
        strategy: str = "fixed_weights",
        live: bool = True,
        kill_switch: bool = False,
        pilot_only: bool = True,
        broker: str = "accepted",
        approve: bool = True,
        budget: str = "1000",
    ) -> None:
        self.clock = FakeClock()
        provider = FixturePortfolioProvider()
        self.broker = RecordingBroker(scenario=broker, clock=self.clock)
        url = f"sqlite:///{scratch / 'desk.sqlite'}"
        self.client = TestClient(
            create_app(
                provider,
                submission_validator=fixture_submission_validator(provider),
                market_data_provider=SpyMarketData(self.clock, ask),
                execution_provider=self.broker,
                order_read_provider=self.broker,
                database_url=url,
                clock=self.clock,
                fixture_identity=True,
                cron_secret="replay-cron-secret",
                market_calendar=AlpacaMarketCalendar(FakeAlpacaCalendar()),
                daily_bar_provider=Bars(),
                strategies={"fixed_weights": FixedWeights, "crashing": Crashing},
            )
        )
        database = fixture_owner(Database(url, self.clock))
        routes = ConnectionStore(database)
        routes.save_connection("fixture", "fixture", "fixture", "fixture", True)
        routes.save_account_route(ACCOUNT, "fixture", ACCOUNT, trade_enabled=True)
        # The owner's Desk automation opt-in (the replay desk uses a fixture route).
        DeskPreferenceStore(database).save(
            automation_enabled=True,
            email_alerts_enabled=False,
            verified_destination_ref=None,
            version=0,
        )
        self.settings(
            live_trading_enabled=live,
            kill_switch_active=kill_switch,
            max_order_shares="100",
            max_order_notional_usd="50000",
            pilot_only=pilot_only,
            version=0,
        )
        assert self.client.post("/api/refresh", headers=OWNER).status_code == 200
        snapshot = account_snapshot(database, ACCOUNT, self.clock())
        assert snapshot is not None
        with database.sessions.begin() as session:
            session.add(
                DailyAccountValueRecord(
                    account_id=ACCOUNT,
                    snapshot_date=PREVIOUS,
                    value=snapshot.equity,
                    currency="USD",
                    recorded_at=self.clock(),
                )
            )
        self.budget = budget
        self.mandates = {
            PILOT: self.strategy(PILOT, strategy, "SPY", "0.5"),
            "core": self.strategy("core", "fixed_weights", "VTI", "0.5"),
        }
        if approve:
            assert self.approve(DAY).status_code == 200

    def settings(self, **body):
        response = self.client.put("/api/trading/settings", json=body, headers=OWNER)
        assert response.status_code == 200, response.text
        return response.json()["settings"]

    def strategy(self, strategy_id: str, strategy: str, symbol: str, weight: str):
        saved = self.client.put(
            f"/api/strategy-schedules/{strategy_id}",
            json={
                "strategy": strategy,
                "params": {"symbol": symbol, "weight": weight},
                "run_at": "09:45",
                "active": True,
            },
            headers=OWNER,
        )
        assert saved.status_code == 200, saved.text
        created = self.client.post(
            "/api/mandates",
            json={
                "strategy_id": strategy_id,
                "strategy_revision": saved.json()["schedule"]["strategy_revision"],
                **mandate(symbol),
                "max_daily_notional_usd": self.budget,
            },
            headers=OWNER,
        )
        assert created.status_code == 200, created.text
        return created.json()["mandate"]

    def approve(self, day: date, strategy_id: str = PILOT, headers=OWNER):
        chosen = self.mandates[strategy_id]
        return self.client.put(
            f"/api/pilot-schedules/{strategy_id}",
            json={
                "strategy_revision": chosen["strategy_revision"],
                "mandate_id": chosen["id"],
                "trading_date": day.isoformat(),
            },
            headers=headers,
        )

    def tick(self, day: date, at: str = "09:45") -> dict[str, dict]:
        """Runs the day's jobs and returns its strategy runs by strategy id."""
        self.clock.set(day, at)
        assert self.client.post("/api/jobs/tick", headers=OWNER).status_code == 200
        runs = self.client.get(
            "/api/jobs/runs", params={"trading_date": day.isoformat()}, headers=OWNER
        ).json()["runs"]
        return {run["key"]: run for run in runs if run["job"] == "strategy"}

    def manual_draft(self) -> str:
        response = self.client.post(
            "/api/order-drafts",
            json={
                "account_id": ACCOUNT,
                "instrument_id": "us-etf:SPY",
                "side": "buy",
                "order_type": "limit",
                "quantity": "1",
                "limit_price": "600",
            },
            headers=OWNER,
        )
        return response.json().get("error", {}).get("code", response.status_code)

    @property
    def submits(self) -> list[tuple[str, str, str]]:
        return self.broker.orders

    @property
    def spy_orders(self) -> int:
        return sum(symbol == "SPY" for symbol, _, _ in self.submits)

    def pilot(self) -> dict:
        return self.client.get("/api/pilot-schedules", headers=OWNER).json()[
            "pilot_schedules"
        ][0]


def codes(run: dict) -> list:
    """Why a strategy run sent nothing: its own code, or its orders' and skips'."""
    detail = run["detail"]
    found = [detail.get("code")]
    for mandate_run in detail.get("runs", []):
        found += [order["code"] for order in mandate_run.get("orders", [])]
        found += [skip["reason"] for skip in mandate_run.get("skipped", [])]
    return [code for code in found if code]


def check(scratch: Path) -> list[tuple[str, bool, str]]:
    def desk(name: str, **options) -> Desk:
        path = scratch / name
        path.mkdir()
        return Desk(path, **options)

    results: list[tuple[str, bool, str]] = []

    happy = desk("happy")
    early = happy.tick(PREVIOUS)
    before = len(happy.submits)
    today = happy.tick(DAY)
    order = today[PILOT]["detail"]["runs"][0]["orders"][0]
    sent = list(happy.submits)
    results.append(
        (
            "one-single-share-spy-buy",
            before == 0
            and codes(early[PILOT]) == ["pilot_not_designated_date"]
            and today[PILOT]["status"] == "ok"
            and sent == [("SPY", "buy", "1")]
            and Decimal(order["limit_price"]) <= 1000
            and len(today[PILOT]["detail"]["runs"]) == 1,
            f"the day before: {codes(early[PILOT])}, 0 orders; on {DAY} the 50% "
            f"target was cut to {sent} at {order['limit_price']}",
        )
    )
    manual = happy.manual_draft()
    results.append(
        (
            "unrelated-paths-stay-closed",
            codes(today["core"]) == ["pilot_only"]
            and today["core"]["status"] == "refused"
            and manual == "pilot_only",
            f"with trading on in pilot-only mode the enabled VTI mandate got "
            f"{codes(today['core'])} and a manual SPY draft got {manual}",
        )
    )
    again = happy.tick(DAY, "09:50")
    later = happy.tick(NEXT)
    reapproved = happy.approve(NEXT)
    results.append(
        (
            "no-duplicate-or-later-run",
            again[PILOT] == today[PILOT]
            and codes(later[PILOT]) == ["pilot_not_designated_date"]
            and reapproved.status_code == 409
            and len(happy.submits) == 1,
            f"a second tick ran nothing; {NEXT}: {codes(later[PILOT])}; approving "
            f"a new date: {reapproved.status_code} "
            f"{reapproved.json()['error']['code']}; "
            f"broker orders: {len(happy.submits)}",
        )
    )
    kept = happy.settings(
        live_trading_enabled=True,
        kill_switch_active=False,
        max_order_shares="100",
        max_order_notional_usd="50000",
        version=1,
    )
    results.append(
        (
            "pilot-only-not-lifted-unasked",
            kept["pilot_only"] is True
            and kept["effective_state"] == "Pilot order only",
            "a settings save that does not name pilot_only left it on",
        )
    )

    for name, options, expected in (
        ("failed-run", {"strategy": "crashing"}, ["RuntimeError"]),
        ("broker-rejection", {"broker": "rejected"}, ["rejected"]),
        ("kill-switch", {"kill_switch": True}, ["kill_switch_active"]),
        ("other-orders-open", {"pilot_only": False}, ["pilot_order_not_permitted"]),
        ("trading-disabled", {"live": False}, ["trading_disabled"]),
        (
            "over-1000-dollars",
            {"ask": "1000.01", "budget": "5000"},
            ["pilot_order_not_permitted"],
        ),
    ):
        case = desk(name, **options)
        first = case.tick(DAY)[PILOT]
        tried = case.spy_orders
        retry = case.tick(NEXT)[PILOT]
        refused = case.approve(NEXT).status_code
        results.append(
            (
                f"no-retry-after-{name}",
                codes(first) == expected
                and tried == (1 if name == "broker-rejection" else 0)
                and case.spy_orders == tried
                and case.pilot()["attempted_at"] is not None
                and codes(retry) == ["pilot_not_designated_date"]
                and refused == 409,
                f"{DAY}: {first['status']} {codes(first)}, broker orders {tried}; "
                f"{NEXT}: {codes(retry)}, broker orders {case.spy_orders}; "
                f"re-approval {refused}",
            )
        )

    gate = desk("approval", approve=False)
    token = gate.client.post(
        "/api/bot-tokens",
        json={"name": "replay-bot", "role": "post_trade_review"},
        headers=OWNER,
    ).json()["token"]
    statuses = [
        gate.approve(DAY, headers={"Authorization": f"Bearer {token}"}).status_code,
        gate.approve(DAY, headers=CRON).status_code,
        gate.approve(DAY, "core").status_code,
        gate.approve(PREVIOUS - timedelta(days=1)).status_code,
    ]
    unapproved = gate.tick(DAY)
    results.append(
        (
            "owner-approval-required",
            statuses == [403, 401, 422, 422]
            and codes(unapproved[PILOT]) == ["pilot_only"]
            and gate.submits == [],
            f"bot token, cron secret, a VTI mandate and a past date: {statuses}; "
            f"with no approval the schedule got {codes(unapproved[PILOT])}",
        )
    )
    return results


def main() -> int:
    scratch = Path(tempfile.mkdtemp(prefix="pilot-schedule-verify-"))
    try:
        results = check(scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    failures = [name for name, passed, _ in results if not passed]
    for name, passed, detail in results:
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")
    print("RESULT:", "FAIL " + ",".join(failures) if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
