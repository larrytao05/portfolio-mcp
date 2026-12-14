import asyncio
from datetime import date, datetime, time

import pytest
from fastapi.testclient import TestClient

from portfolio_mcp.database import Database
from portfolio_mcp.desk_preferences import DeskPreferenceStore
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.market_calendar import (
    MARKET_TIME_ZONE,
    AlpacaMarketCalendar,
    WeekdayMarketCalendar,
)
from portfolio_mcp.provider import ProviderResponseError
from portfolio_mcp.tenancy import fixture_owner
from tests.tenant_support import create_app
from tests.test_verification_skill import load_helper

desk = load_helper("verify_desk_jobs")


def runs_by_name(result: dict) -> dict[str, dict]:
    return {f"{run['job']}:{run['key']}": run for run in result["runs"]}


def test_replayed_trading_day_passes_every_check(tmp_path) -> None:
    failed = [name for name, ok, _ in desk.evaluate(desk.replay(tmp_path)) if not ok]
    assert failed == []


def test_kill_switch_overrides_the_scheduled_run(tmp_path) -> None:
    result = desk.replay(tmp_path, kill_switch=True)
    runs = runs_by_name(result)
    assert result["submits"] == []
    assert runs["strategy:core"]["status"] == "refused"
    order = runs["strategy:core"]["detail"]["runs"][0]["orders"][0]
    assert (order["order_id"], order["code"]) == (None, "kill_switch_active")
    assert runs["strategy:tech"]["detail"]["code"] == "stale_data"
    assert not any(run["job"] == "reconcile" for run in result["runs"])


def test_long_strategy_ids_get_a_run_id_mandates_accept() -> None:
    from portfolio_mcp import desk_jobs

    schedule = desk_jobs.StrategySchedule("s" * 64, "fixed_weights", {}, "09:45", True)
    run_id = desk_jobs._run_id(desk.DAY, schedule)
    assert len(run_id) == 64 and run_id != desk_jobs._run_id(
        date(2026, 9, 14), schedule
    )
    short = desk_jobs.StrategySchedule("core", "fixed_weights", {}, "09:45", True)
    assert desk_jobs._run_id(desk.DAY, short) == "2026-09-11:core"


def client_at(tmp_path, at: datetime, **options) -> TestClient:
    return TestClient(
        create_app(
            FixturePortfolioProvider(),
            database_url=f"sqlite:///{tmp_path / 'desk.db'}",
            clock=lambda: at,
            strategies={"fixed_weights": desk.FixedWeights},
            **options,
        )
    )


def opt_in(tmp_path) -> None:
    owner = fixture_owner(Database(f"sqlite:///{tmp_path / 'desk.db'}"))
    DeskPreferenceStore(owner).save(
        automation_enabled=True,
        email_alerts_enabled=False,
        verified_destination_ref=None,
        version=0,
    )


def test_strategy_first_seen_after_the_close_is_missed_not_run(tmp_path) -> None:
    after_close = datetime.combine(desk.DAY, time(16, 40), MARKET_TIME_ZONE)
    client = client_at(tmp_path, after_close)
    schedule = {
        "strategy": "fixed_weights",
        "params": {"symbol": "VTI", "weight": "0.5"},
        "run_at": "09:45",
        "active": True,
    }
    assert client.put("/api/strategy-schedules/core", json=schedule).status_code == 200
    paused = {**schedule, "active": False}
    assert client.put("/api/strategy-schedules/paused", json=paused).status_code == 200
    opt_in(tmp_path)

    ran = {
        run["job"] + run["key"]: run
        for run in client.post("/api/jobs/tick").json()["ran"]
    }

    assert ran["strategycore"]["status"] == "missed"
    assert "strategypaused" not in ran
    assert ran["summary"]["detail"]["orders"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"run_at": "25:00"},
        {"run_at": "9:45"},
        {"run_at": "09:4\uff15"},
        {"strategy": "not_registered"},
        {"params": {"ticker": "VTI"}},
        {"active": "yes"},
    ],
)
def test_invalid_schedules_are_rejected(tmp_path, change) -> None:
    client = client_at(tmp_path, datetime.combine(desk.DAY, time(8), MARKET_TIME_ZONE))
    schedule = {
        "strategy": "fixed_weights",
        "params": {"symbol": "VTI", "weight": "0.5"},
        "run_at": "09:45",
        "active": True,
    }
    response = client.put("/api/strategy-schedules/core", json={**schedule, **change})
    assert response.status_code == 422
    assert client.get("/api/strategy-schedules").json() == {"schedules": []}


def test_alpaca_calendar_parses_sessions_and_rejects_bad_rows() -> None:
    class Source:
        def __init__(self, rows: object) -> None:
            self.rows = rows

        async def get_calendar(self, start: date, end: date) -> object:
            return self.rows

    start, end = date(2026, 11, 26), date(2026, 11, 27)
    early = {"date": "2026-11-27", "open": "09:30", "close": "13:00"}
    sessions = asyncio.run(AlpacaMarketCalendar(Source([early])).sessions(start, end))
    assert sessions[0].close_at == datetime(
        2026, 11, 27, 13, 0, tzinfo=MARKET_TIME_ZONE
    )
    for rows in (
        {},
        [{"date": "2026-11-27"}],
        ["x"],
        [{**early, "date": "2027-01-04"}],
    ):
        with pytest.raises(ProviderResponseError):
            asyncio.run(AlpacaMarketCalendar(Source(rows)).sessions(start, end))
    weekdays = asyncio.run(WeekdayMarketCalendar().sessions(start, date(2026, 11, 30)))
    assert [session.day.day for session in weekdays] == [26, 27, 30]
