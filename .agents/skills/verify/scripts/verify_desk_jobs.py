#!/usr/bin/env python3
"""Replay one trading day of the desk's scheduled jobs on a fake clock and broker."""

import shutil
import sys
import tempfile
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from portfolio_mcp.api.app import create_app  # noqa: E402
from portfolio_mcp.browser_sessions import BrowserSessionStore  # noqa: E402
from portfolio_mcp.connection_store import ConnectionStore  # noqa: E402
from portfolio_mcp.database import Database  # noqa: E402
from portfolio_mcp.desk_preferences import DeskPreferenceStore  # noqa: E402
from portfolio_mcp.execution import (  # noqa: E402
    FillSummary,
    FixtureExecutionProvider,
    OrderState,
)
from portfolio_mcp.fixtures import (  # noqa: E402
    FixtureMarketDataProvider,
    FixturePortfolioProvider,
)
from portfolio_mcp.google_sign_in import (  # noqa: E402
    GOOGLE_ISSUER,
    GoogleSettings,
    GoogleSignIn,
)
from portfolio_mcp.market_calendar import AlpacaMarketCalendar  # noqa: E402
from portfolio_mcp.price_store import DailyBar  # noqa: E402
from portfolio_mcp.risk_state import account_snapshot  # noqa: E402
from portfolio_mcp.schema import (  # noqa: E402
    DailyAccountValueRecord,
    PositionRecord,
)
from portfolio_mcp.tenancy import ScopedDatabase  # noqa: E402
from portfolio_mcp.trading_service import fixture_submission_validator  # noqa: E402
from portfolio_mcp.trading_settings_store import (  # noqa: E402
    replace_trading_settings,
)
from portfolio_mcp.users import UserStore  # noqa: E402

NY = ZoneInfo("America/New_York")
DAY = date(2026, 9, 11)
PREVIOUS = date(2026, 9, 10)
ACCOUNT = "schwab-taxable-demo"
CRON = {"Authorization": "Bearer replay-cron-secret"}
EXPECTED_ORDER = [
    "refresh",
    "memo_check",
    "strategy:core",
    "strategy:follow",
    "reconcile",
    "reconcile",
    "strategy:hedge",
    "strategy:broken",
    "strategy:tech",
    "summary",
]


@dataclass(frozen=True)
class FixedWeights:
    """Replay-only strategy: the scheduler never picks weights itself."""

    symbol: str
    weight: str
    name = "fixed_weights"

    @property
    def params(self):
        return {"symbol": self.symbol, "weight": self.weight}

    @property
    def symbols(self):
        return (self.symbol,)

    def target_weights(self, view):
        return {self.symbol: Decimal(self.weight)}


class Crashing(FixedWeights):
    """Replay-only strategy whose code raises, so its job fails."""

    name = "crashing"

    def target_weights(self, view):
        raise RuntimeError("strategy bug")


class FakeSender:
    """Stands in for the phone: records every alert, and can be made to fail."""

    channel = "fake"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.failures = 0

    async def send(self, title: str, body: str) -> None:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("alert service unreachable")
        self.sent.append((title, body))


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime.combine(DAY, time(8, 0), NY)

    def __call__(self) -> datetime:
        return self.now

    def set(self, day: date, at: str) -> None:
        self.now = datetime.combine(day, time.fromisoformat(at), NY)


class FakeBroker(FixtureExecutionProvider):
    """Loses the reply to the first submission, then fills the order on request."""

    def fill(self, price: str) -> None:
        for broker_id, snapshot in list(self._snapshots_by_broker_id.items()):
            if snapshot.state == OrderState.ACCEPTED:
                self._snapshots_by_broker_id[broker_id] = replace(
                    snapshot,
                    state=OrderState.FILLED,
                    status_label="FILLED",
                    updated_at=self._clock(),
                    fill=FillSummary(snapshot.quantity, Decimal(price)),
                )


class FakeAlpacaCalendar:
    """Alpaca-shaped calendar rows: weekdays, with 2026-09-07 closed for Labor Day."""

    fail = False

    async def get_calendar(self, start: date, end: date) -> object:
        if self.fail:
            raise RuntimeError("calendar outage")
        days = (start + timedelta(days=n) for n in range((end - start).days + 1))
        return [
            {"date": day.isoformat(), "open": "09:30", "close": "16:00"}
            for day in days
            if day.weekday() < 5 and day != date(2026, 9, 7)
        ]


class FakeBars:
    """VTI has the previous session's bar; NVDA's feed stopped a day earlier."""

    last = {"VTI": PREVIOUS, "NVDA": PREVIOUS - timedelta(days=1)}

    def get_daily_bars(self, symbols, start, end):
        result = {}
        for symbol in symbols:
            if symbol not in self.last:
                continue
            days = (start + timedelta(days=n) for n in range((end - start).days + 1))
            result[symbol] = [
                DailyBar(
                    symbol,
                    day,
                    Decimal(100),
                    Decimal(101),
                    Decimal(99),
                    Decimal(100),
                    1_000_000,
                    Decimal(100),
                    "replay",
                )
                for day in days
                if day.weekday() < 5 and day <= self.last[symbol]
            ]
        return result


class ReplayBars(FakeBars):
    """The rest of the universe is current, so the shared sync completes."""

    def get_daily_bars(self, symbols, start, end):
        self.last = {symbol: PREVIOUS for symbol in symbols} | FakeBars.last
        return super().get_daily_bars(symbols, start, end)


def mandate(symbol: str) -> dict:
    return {
        "account_id": ACCOUNT,
        "allowed_symbols": [symbol],
        "max_position_weight": "0.75",
        "max_daily_notional_usd": "5000",
        "max_daily_orders": 5,
        "max_daily_loss_pct": "3",
        "max_drawdown_pct": "10",
        "market_hours_only": True,
        "enabled": True,
    }


def owner_sign_in(subject: str) -> GoogleSignIn:
    settings = GoogleSettings(
        "replay.apps.googleusercontent.com",
        "replay-client-secret",
        "https://testserver",
        subject,
    )
    return GoogleSignIn(settings, lambda url: {"keys": []})


def replay(scratch: Path, kill_switch: bool = False) -> dict:
    clock, calendar = FakeClock(), FakeAlpacaCalendar()
    provider = FixturePortfolioProvider()
    broker = FakeBroker(scenario="accepted_then_unknown", clock=clock)
    sender = FakeSender()
    database_url = f"sqlite:///{scratch / 'desk.sqlite'}"
    base = Database(database_url, clock)
    owner_user = UserStore(base).bind_owner(GOOGLE_ISSUER, "100000000000000000001")
    database = ScopedDatabase(base, owner_user.id, is_legacy_owner=True)
    client = TestClient(
        create_app(
            provider,
            submission_validator=fixture_submission_validator(provider),
            market_data_provider=FixtureMarketDataProvider(),
            execution_provider=broker,
            order_read_provider=broker,
            database_url=database_url,
            clock=clock,
            google=owner_sign_in(owner_user.subject),
            cron_secret="replay-cron-secret",
            market_calendar=AlpacaMarketCalendar(calendar),
            daily_bar_provider=ReplayBars(),
            strategies={"fixed_weights": FixedWeights, "crashing": Crashing},
            alert_sender=sender,
        )
    )
    sessions = BrowserSessionStore(base)
    owner: dict[str, str] = {}

    def sign_in() -> None:
        # Browser sessions last hours; the replay spans days.
        owner["Cookie"] = f"__Host-portfolio_session={sessions.create(owner_user.id)}"

    sign_in()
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
    replace_trading_settings(
        database,
        live_trading_enabled=True,
        kill_switch_active=kill_switch,
        max_order_shares=Decimal("100"),
        max_order_notional_usd=Decimal("50000"),
        updated_at=clock(),
        expected_version=0,
    )
    first = client.post("/api/refresh", headers=owner)
    assert first.status_code == 200, first.text
    snapshot = account_snapshot(database, ACCOUNT, clock())
    assert snapshot is not None
    with database.sessions.begin() as session:
        session.add(
            DailyAccountValueRecord(
                account_id=ACCOUNT,
                snapshot_date=PREVIOUS,
                value=snapshot.equity,
                currency="USD",
                recorded_at=clock(),
            )
        )
    for strategy_id, strategy, symbol, weight, run_at in (
        ("core", "fixed_weights", "VTI", "0.5", "09:45"),
        ("follow", "fixed_weights", "VTI", "0.5", "09:45"),
        ("hedge", "fixed_weights", "VTI", "0.5", "10:30"),
        ("broken", "crashing", "VTI", "0.5", "11:00"),
        ("tech", "fixed_weights", "NVDA", "0.3", "15:30"),
    ):
        created = client.post(
            "/api/mandates",
            json={"strategy_id": strategy_id, **mandate(symbol)},
            headers=owner,
        )
        assert created.status_code == 200, created.text
        saved = client.put(
            f"/api/strategy-schedules/{strategy_id}",
            json={
                "strategy": strategy,
                "params": {"symbol": symbol, "weight": weight},
                "run_at": run_at,
                "active": True,
            },
            headers=owner,
        )
        assert saved.status_code == 200, saved.text

    timeline: list[tuple[str, dict]] = []

    def tick(day: date, at: str) -> dict:
        clock.set(day, at)
        sign_in()
        # The owner's own tick reports per-job results; the cron reply is counts only.
        response = client.post("/api/jobs/tick", headers=owner)
        assert response.status_code == 200, response.text
        timeline.append((f"{day} {at}", response.json()))
        return response.json()

    weekend = tick(date(2026, 9, 12), "10:00")
    holiday = tick(date(2026, 9, 7), "10:00")
    calendar.fail = True
    outage = tick(DAY, "09:45")
    tick(DAY, "09:45")
    # The scheduler, not a manual tick, alerts the owner about the outage.
    assert client.get("/api/jobs/tick", headers=CRON).status_code == 200
    assert client.get("/api/jobs/tick", headers=CRON).status_code == 200
    calendar.fail = False
    tick(DAY, "08:00")
    tick(DAY, "08:30")
    tick(DAY, "09:45")
    broker.scenario = "accepted"
    tick(DAY, "09:46")
    broker.fill("333.30")
    tick(DAY, "09:47")
    repeat = tick(DAY, "09:47")
    # The market falls: the account is now 5% under yesterday's close, past the
    # mandates' 3% daily loss limit.
    with database.sessions.begin() as session:
        for position in session.scalars(
            select(PositionRecord).where(PositionRecord.account_id == ACCOUNT)
        ):
            assert position.market_value is not None
            position.market_value *= Decimal("0.95")
    tick(DAY, "10:30")
    tick(DAY, "11:00")
    # The alert service is down when the stale-data halt happens.
    sender.failures = 1
    tick(DAY, "15:30")
    sent_while_down = len(sender.sent)
    tick(DAY, "15:35")
    tick(DAY, "16:35")
    after = tick(DAY, "16:50")

    cron = client.get("/api/jobs/tick", headers=CRON)
    runs = client.get(
        "/api/jobs/runs", params={"trading_date": DAY.isoformat()}, headers=owner
    ).json()["runs"]
    alerts = client.get(
        "/api/jobs/alerts", params={"trading_date": DAY.isoformat()}, headers=owner
    ).json()
    token = client.post(
        "/api/bot-tokens",
        json={"name": "replay-bot", "role": "post_trade_review"},
        headers=owner,
    ).json()["token"]
    bot = {"Authorization": f"Bearer {token}"}
    denied = [
        client.request(method, path, headers=headers, json=body).status_code
        for method, path, headers, body in (
            ("GET", "/api/jobs/tick", bot, None),
            ("POST", "/api/jobs/tick", bot, None),
            ("GET", "/api/jobs/runs", bot, None),
            ("GET", "/api/jobs/alerts", bot, None),
            ("PUT", "/api/strategy-schedules/core", bot, {}),
            ("GET", "/api/jobs/tick", {"Authorization": "Bearer wrong"}, None),
            ("GET", "/api/jobs/tick", {}, None),
            ("GET", "/api/orders", CRON, None),
            ("GET", "/api/jobs/alerts", CRON, None),
            ("POST", "/api/mandates", CRON, {}),
        )
    ]
    return {
        "timeline": timeline,
        "cron": (cron.status_code, cron.json()),
        "runs": runs,
        "closed": [weekend["status"], holiday["status"]],
        "outage": outage,
        "repeat": repeat,
        "after": after,
        "denied": denied,
        "alerts": alerts,
        "sent": sender.sent,
        "sent_while_down": sent_while_down,
        "submits": [call for call in broker.invocations if call[0] == "submit"],
        "environment": routes.account_route(ACCOUNT).environment,  # type: ignore[union-attr]
    }


def evaluate(result: dict) -> list[tuple[str, bool, str]]:
    runs = result["runs"]

    def label(run: dict) -> str:
        return f"{run['job']}:{run['key']}" if run["job"] == "strategy" else run["job"]

    def one(name: str) -> dict:
        return next(run for run in runs if label(run) == name)

    order = [label(run) for run in runs]
    core, follow, tech = (
        one(f"strategy:{name}") for name in ("core", "follow", "tech")
    )
    hedge, broken = one("strategy:hedge"), one("strategy:broken")
    reconciles = [run for run in runs if run["job"] == "reconcile"]
    stored = result["alerts"]["alerts"]
    titles = [title for title, _ in result["sent"]]

    def sent(name: str, code: str) -> int:
        return sum(f"{name} ({code})" in title for title in titles)

    alerted = {
        case: sent(name, code)
        for case, name, code in (
            ("unknown order halt", "strategy follow", "unknown_order"),
            ("stale data halt", "strategy tech", "stale_data"),
            ("daily loss limit", "strategy hedge", "daily_loss_limit_reached"),
            ("failed job", "strategy broken", "RuntimeError"),
            ("calendar outage", "tick", "calendar_unavailable"),
        )
    }
    stale_alert = next((a for a in stored if a["code"] == "stale_data"), {})
    summary = one("summary")["detail"]
    core_order = core["detail"]["runs"][0]["orders"][0]
    first, second = (run["detail"]["orders"][0] for run in reconciles)
    return [
        ("job-order", order == EXPECTED_ORDER, " -> ".join(order)),
        (
            "calendar",
            result["closed"] == ["market_closed", "market_closed"]
            and result["outage"] == {"status": "calendar_unavailable", "ran": []},
            f"Saturday and Labor Day: {result['closed']}; "
            f"calendar outage: {result['outage']['status']}, nothing ran",
        ),
        (
            "strategy-under-mandate",
            core["status"] == "ok"
            and core["detail"]["target_weights"] == {"VTI": "0.5"}
            and core_order["symbol"] == "VTI"
            and len(result["submits"]) == 1
            and result["environment"] == "fixture",
            f"core ran at {core['scheduled_for']} and sent {core_order['side']} "
            f"{core_order['quantity']} VTI through its mandate; broker submissions: "
            f"{len(result['submits'])}; account environment {result['environment']}",
        ),
        (
            "unknown-order-caught",
            core_order["state"] == "UNKNOWN"
            and follow["status"] == "halted"
            and follow["detail"]["code"] == "unknown_order"
            and (first["before"], first["after"]) == ("UNKNOWN", "ACCEPTED")
            and reconciles[0]["detail"]["unknown_orders_caught"] == [first["order_id"]]
            and summary["unknown_orders_caught"] == [first["order_id"]],
            f"the broker's reply was lost so the order was saved as "
            f"{core_order['state']}; follow was halted with "
            f"{follow['detail']['code']}; reconcile at {reconciles[0]['key']} found it "
            f"at the broker: {first['before']} -> {first['after']}",
        ),
        (
            "fills-reconciled",
            (second["before"], second["after"]) == ("ACCEPTED", "FILLED")
            and second["filled_quantity"] == core_order["quantity"]
            and summary["orders"][0]["state"] == "FILLED"
            and summary["still_open"] == 0,
            f"reconcile at {reconciles[1]['key']}: {second['before']} -> "
            f"{second['after']}, filled {second['filled_quantity']} at "
            f"{summary['orders'][0]['average_fill_price']}",
        ),
        (
            "stale-data-halt",
            tech["status"] == "halted"
            and tech["detail"]["code"] == "stale_data"
            and tech["detail"]["stale_symbols"] == ["NVDA"]
            and "runs" not in tech["detail"],
            f"tech needed the {tech['detail']['expected_bar_date']} bar, latest NVDA "
            f"bar is {tech['detail']['latest_bar_dates']['NVDA']}: halted with "
            f"{tech['detail']['code']}, no order sent",
        ),
        (
            "memo-not-blocking",
            one("memo_check")["detail"]["macro_memo_today"] is False
            and core["detail"]["memo"]["latest_regime"] is None
            and core["status"] == "ok",
            "no analyst memo arrived; the check logged it and core still traded",
        ),
        (
            "idempotent",
            result["repeat"]["ran"] == [] and result["after"]["ran"] == [],
            "a repeated tick and a tick after the summary ran nothing again",
        ),
        (
            "summary",
            summary["halts"]
            == [
                {"job": "strategy", "key": "follow", "code": "unknown_order"},
                {"job": "strategy", "key": "hedge", "code": "daily_loss_limit_reached"},
                {"job": "strategy", "key": "tech", "code": "stale_data"},
            ]
            and summary["reconcile_runs"] == 2,
            f"end-of-day summary lists {len(summary['orders'])} order, "
            f"{len(summary['halts'])} halts, {summary['reconcile_runs']} reconciles",
        ),
        (
            "loss-limit-and-failure",
            hedge["status"] == "halted"
            and hedge["detail"]["code"] == "daily_loss_limit_reached"
            and broken["status"] == "failed"
            and broken["detail"] == {"code": "RuntimeError"}
            and len(result["submits"]) == 1,
            f"after a 5% fall hedge was halted with {hedge['detail']['code']}; "
            f"broken's strategy code raised and the job is {broken['status']}; "
            f"neither sent an order",
        ),
        (
            "alerts-exactly-once",
            all(count == 1 for count in alerted.values())
            and len(titles) == len(alerted) == len(stored)
            and all(a["sent_at"] and a["channel"] == "fake" for a in stored),
            f"{len(titles)} alerts reached the fake sender, one per case: "
            + "; ".join(f"{case} x{count}" for case, count in alerted.items())
            + "; ok, refused, skipped and repeated ticks sent none",
        ),
        (
            "alert-retried",
            result["sent_while_down"] == len(titles) - 1
            and stale_alert.get("attempts") == 2
            and stale_alert.get("sent_at") is not None,
            f"the sender was down at 15:30 so the stale-data alert was stored "
            f"unsent; the 15:35 tick sent it on attempt "
            f"{stale_alert.get('attempts')}, once",
        ),
        (
            "access",
            result["denied"] == [403, 403, 403, 403, 403, 401, 401, 401, 401, 401]
            and result["cron"][0] == 200
            and set(result["cron"][1]) <= {"status", "trading_date", "users", "jobs"},
            f"bot token on tick/runs/alerts/schedules, wrong or missing secret on "
            f"tick, and the cron secret on orders/alerts/mandates: "
            f"{result['denied']}; the cron reply "
            f"carries aggregate counts only",
        ),
    ]


def main() -> int:
    scratch = Path(tempfile.mkdtemp(prefix="desk-jobs-verify-"))
    try:
        result = replay(scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    for at, response in result["timeline"]:
        ran = [
            f"{run['job']}{':' + run['key'] if run['key'] else ''}={run['status']}"
            for run in response["ran"]
        ]
        print(f"TICK {at} ET {response['status']}: {', '.join(ran) or 'nothing due'}")
    failures = []
    for name, passed, detail in evaluate(result):
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")
        if not passed:
            failures.append(name)
    print("RESULT:", "FAIL " + ",".join(failures) if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
