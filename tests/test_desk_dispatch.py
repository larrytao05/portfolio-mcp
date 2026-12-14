import asyncio
from collections.abc import Sequence
from datetime import UTC, date, datetime

import pytest

from portfolio_mcp.desk_dispatch import (
    DeskDispatcher,
    MarketDay,
    PausedError,
    rotation,
)
from portfolio_mcp.market_calendar import MARKET_TIME_ZONE, MarketSession

TODAY = date(2026, 12, 15)
PREVIOUS = date(2026, 12, 14)
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)


def session(day: date) -> MarketSession:
    return MarketSession(
        day,
        datetime(day.year, day.month, day.day, 9, 30, tzinfo=MARKET_TIME_ZONE),
        datetime(day.year, day.month, day.day, 16, 0, tzinfo=MARKET_TIME_ZONE),
    )


class Calendar:
    def __init__(self, fail: bool = False, days=(PREVIOUS, TODAY)) -> None:
        self.fail = fail
        self.days = days

    async def sessions(self, start: date, end: date) -> list[MarketSession]:
        if self.fail:
            raise ConnectionError
        return [session(day) for day in self.days]


class Users:
    def __init__(self, ids: Sequence[str], drop: frozenset[str] = frozenset()):
        self.ids = list(ids)
        self.drop = drop

    def eligible(self) -> list[str]:
        return self.ids

    def still_eligible(self, user_id: str) -> bool:
        return user_id not in self.drop


class Cursor:
    def __init__(self, last: str | None = None) -> None:
        self.last = last

    def last_served(self) -> str | None:
        return self.last

    def mark_served(self, user_id: str) -> None:
        self.last = user_id


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Runner:
    def __init__(self, clock: Clock, cost: float = 1.0, fail=frozenset()) -> None:
        self.clock = clock
        self.cost = cost
        self.fail = fail
        self.served: list[str] = []
        self.days: list[MarketDay] = []
        self.trading: list[bool] = []

    async def __call__(self, user_id, day, now, may_start, trading):
        self.days.append(day)
        self.trading.append(trading)
        self.clock.now += self.cost
        if user_id in self.fail:
            raise TimeoutError("slow broker for secret-strategy")
        self.served.append(user_id)
        jobs = [("strategy", "ok"), ("refresh", "ok")] if may_start() else []
        return {"ran": [{"job": job, "status": status} for job, status in jobs]}


def users_of(result: dict[str, object]) -> dict[str, int]:
    users = result["users"]
    assert isinstance(users, dict)
    return users


def dispatcher(users, cursor, runner, clock, **kwargs) -> DeskDispatcher:
    return DeskDispatcher(
        calendar=kwargs.pop("calendar", Calendar()),
        clock=lambda: NOW,
        users=users,
        cursor=cursor,
        run_user=runner,
        monotonic=clock,
        **kwargs,
    )


def test_rotation_resumes_after_last_served() -> None:
    assert rotation(["c", "a", "b"], None) == ["a", "b", "c"]
    assert rotation(["c", "a", "b"], "b") == ["c", "a", "b"]
    assert rotation(["a", "c"], "b") == ["c", "a"]


def test_serves_each_user_once_with_a_counts_only_report() -> None:
    clock = Clock()
    runner = Runner(clock)
    cursor = Cursor()

    result = asyncio.run(dispatcher(Users(["b", "a"]), cursor, runner, clock).tick())

    assert runner.served == ["a", "b"]
    assert runner.days[0] == MarketDay(TODAY, PREVIOUS, session(TODAY))
    assert cursor.last == "b"
    assert result == {
        "status": "ok",
        "trading_date": TODAY.isoformat(),
        "users": {"served": 2, "failed": 0, "skipped": 0, "deferred": 0},
        "jobs": {"refresh": {"ok": 2}, "strategy": {"ok": 2}},
    }


def test_stops_before_the_deadline_and_resumes_fairly() -> None:
    clock = Clock()
    runner = Runner(clock, cost=20.0)
    cursor = Cursor()
    users = Users(["a", "b", "c"])

    first = asyncio.run(dispatcher(users, cursor, runner, clock).tick())
    clock.now = 0.0
    second = asyncio.run(dispatcher(users, cursor, runner, clock).tick())

    assert first["users"] == {"served": 2, "failed": 0, "skipped": 0, "deferred": 1}
    assert users_of(second)["served"] == 2
    assert runner.served == ["a", "b", "c", "a"]


def test_batch_size_bounds_users_per_tick() -> None:
    clock = Clock()
    runner = Runner(clock, cost=0.0)

    result = asyncio.run(
        dispatcher(Users(["a", "b", "c"]), Cursor(), runner, clock, batch_size=2).tick()
    )

    assert runner.served == ["a", "b"]
    assert users_of(result)["deferred"] == 1


def test_one_failing_user_does_not_stop_the_rest_or_leak_errors() -> None:
    clock = Clock()
    runner = Runner(clock, fail=frozenset({"a"}))
    cursor = Cursor()

    result = asyncio.run(dispatcher(Users(["a", "b"]), cursor, runner, clock).tick())

    assert runner.served == ["b"]
    assert cursor.last == "b"
    assert result["users"] == {"served": 1, "failed": 1, "skipped": 0, "deferred": 0}
    assert "secret" not in repr(result) and "a" not in users_of(result)


def test_rechecks_eligibility_before_each_user() -> None:
    clock = Clock()
    runner = Runner(clock)

    result = asyncio.run(
        dispatcher(Users(["a", "b"], frozenset({"a"})), Cursor(), runner, clock).tick()
    )

    assert runner.served == ["b"]
    assert users_of(result)["skipped"] == 1


def test_unavailable_calendar_runs_nobody() -> None:
    clock = Clock()
    runner = Runner(clock)
    raised: list[date] = []

    async def alert(day: date) -> None:
        raised.append(day)

    result = asyncio.run(
        dispatcher(
            Users(["a"]),
            Cursor(),
            runner,
            clock,
            calendar=Calendar(fail=True),
            calendar_unavailable=alert,
        ).tick()
    )

    assert result == {"status": "calendar_unavailable", "trading_date": None}
    assert runner.served == [] and raised == [TODAY]


def test_closed_market_runs_nobody() -> None:
    clock = Clock()
    runner = Runner(clock)

    result = asyncio.run(
        dispatcher(
            Users(["a"]), Cursor(), runner, clock, calendar=Calendar(days=(PREVIOUS,))
        ).tick()
    )

    assert result["status"] == "market_closed"
    assert runner.served == []


def test_shared_sync_runs_once_before_users() -> None:
    clock = Clock()
    order: list[str] = []

    async def sync(day, now, may_start) -> str:
        order.append("sync")
        return "ok"

    async def run_user(user_id, day, now, may_start, trading):
        order.append(user_id)
        return {"ran": []}

    result = asyncio.run(
        dispatcher(
            Users(["a", "b"]), Cursor(), run_user, clock, sync_market_data=sync
        ).tick()
    )

    assert order == ["sync", "a", "b"]
    assert result["jobs"] == {"sync_bars": {"ok": 1}}


@pytest.mark.parametrize("outcome", ["failed", "incomplete", "busy", "deferred"])
def test_unready_shared_data_still_serves_users_without_trading(outcome) -> None:
    clock = Clock()
    runner = Runner(clock)

    async def sync(day, now, may_start) -> str:
        if outcome == "failed":
            raise TimeoutError("bars down")
        return outcome

    result = asyncio.run(
        dispatcher(
            Users(["a", "b"]), Cursor(), runner, clock, sync_market_data=sync
        ).tick()
    )

    assert runner.served == ["a", "b"]
    assert runner.trading == [False, False]
    jobs = result["jobs"]
    assert isinstance(jobs, dict) and jobs["sync_bars"] == {outcome: 1}


def test_ready_shared_data_lets_users_trade() -> None:
    clock = Clock()
    runner = Runner(clock)

    async def sync(day, now, may_start) -> str | None:
        return None

    asyncio.run(
        dispatcher(Users(["a"]), Cursor(), runner, clock, sync_market_data=sync).tick()
    )

    assert runner.trading == [True]


def test_a_paused_user_cannot_tick_by_hand() -> None:
    clock = Clock()
    runner = Runner(clock)
    paused = dispatcher(Users([], drop=frozenset({"a"})), Cursor(), runner, clock)

    with pytest.raises(PausedError):
        asyncio.run(paused.tick_user("a"))
    assert runner.served == []
