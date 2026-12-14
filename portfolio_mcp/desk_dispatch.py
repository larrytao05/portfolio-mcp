"""Fans one scheduler tick out to each eligible user's own desk.

The scheduler's GET carries no tenant: this decides who is served, in a fair
rotation that survives restarts, and stops before the hosted 60 second cutoff.
Each user's jobs run in that user's own scoped scheduler; the report holds only
counts, never a user, strategy, order or error message.
"""

import time as monotonic_time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from portfolio_mcp.market_calendar import (
    MARKET_TIME_ZONE,
    MarketCalendar,
    MarketSession,
)

SOFT_DEADLINE = 45.0
UNIT_BUDGET = 10.0
BATCH_SIZE = 25
CALENDAR_LOOKBACK = timedelta(days=10)

Detail = dict[str, object]
MayStart = Callable[[], bool]


@dataclass(frozen=True)
class MarketDay:
    today: date
    previous: date
    session: MarketSession


class EligibleUsers(Protocol):
    def eligible(self) -> Sequence[str]:
        """Enabled, admitted, opted-in users, ordered by id."""
        ...

    def still_eligible(self, user_id: str) -> bool: ...


class DispatchCursor(Protocol):
    def last_served(self) -> str | None: ...

    def mark_served(self, user_id: str) -> None: ...


class UserTick(Protocol):
    async def __call__(
        self,
        user_id: str,
        day: MarketDay,
        now: datetime,
        may_start: MayStart,
        trading: bool,
    ) -> Detail:
        """Runs the user's due jobs; `ran` lists each job run with its status.

        With `trading` False the shared market data is not ready: strategies
        wait unclaimed while refresh, reconciliation and alerts still run.
        """
        ...


SharedSync = Callable[[MarketDay, datetime, MayStart], Awaitable[str | None]]
# Shared sync outcomes that leave the day's bars unusable for trading.
NOT_READY = frozenset({"failed", "incomplete", "busy", "deferred"})


class PausedError(Exception):
    pass


CalendarAlert = Callable[[date], Awaitable[None]]


def rotation(users: Sequence[str], last_served: str | None) -> list[str]:
    """Users in id order, starting after the one served last."""
    ordered = sorted(set(users))
    if last_served is None:
        return ordered
    later = [user for user in ordered if user > last_served]
    return later + [user for user in ordered if user <= last_served]


class DeskDispatcher:
    def __init__(
        self,
        *,
        calendar: MarketCalendar,
        clock: Callable[[], datetime],
        users: EligibleUsers,
        cursor: DispatchCursor,
        run_user: UserTick,
        sync_market_data: SharedSync | None = None,
        calendar_unavailable: CalendarAlert | None = None,
        monotonic: Callable[[], float] = monotonic_time.monotonic,
        soft_deadline: float = SOFT_DEADLINE,
        unit_budget: float = UNIT_BUDGET,
        batch_size: int = BATCH_SIZE,
    ) -> None:
        self._calendar = calendar
        self._clock = clock
        self._users = users
        self._cursor = cursor
        self._run_user = run_user
        self._sync = sync_market_data
        self._calendar_unavailable = calendar_unavailable
        self._monotonic = monotonic
        self._soft_deadline = soft_deadline
        self._unit_budget = unit_budget
        self._batch_size = batch_size

    async def tick(self) -> Detail:
        may_start = self._budget()
        now = self._clock().astimezone(UTC)
        today = now.astimezone(MARKET_TIME_ZONE).date()
        day = await self._market_day(today)
        if day is None:
            if self._calendar_unavailable is not None:
                try:
                    await self._calendar_unavailable(today)
                except Exception:
                    pass
            return {"status": "calendar_unavailable", "trading_date": None}
        if not isinstance(day, MarketDay):
            return {"status": "market_closed", "trading_date": today.isoformat()}

        jobs: Counter[tuple[str, str]] = Counter()
        synced = await self._shared_sync(day, now, may_start)
        if synced is not None:
            jobs[("sync_bars", synced)] += 1
        trading = synced not in NOT_READY

        users = Counter[str]()
        queue = rotation(self._users.eligible(), self._cursor.last_served())
        for index, user_id in enumerate(queue):
            if index >= self._batch_size or not may_start():
                users["deferred"] = len(queue) - index
                break
            if not self._users.still_eligible(user_id):
                users["skipped"] += 1
                continue
            try:
                result = await self._run_user(user_id, day, now, may_start, trading)
            except Exception:
                users["failed"] += 1
            else:
                users["served"] += 1
                jobs.update(_runs(result))
            # A user whose work failed still yields the next turn.
            self._cursor.mark_served(user_id)
        return {
            "status": "ok",
            "trading_date": today.isoformat(),
            "users": {
                key: users[key] for key in ("served", "failed", "skipped", "deferred")
            },
            "jobs": _job_counts(jobs),
        }

    async def tick_user(self, user_id: str) -> Detail:
        """One user's own tick, under the same pause, sync and budget rules."""
        if not self._users.still_eligible(user_id):
            raise PausedError
        may_start = self._budget()
        now = self._clock().astimezone(UTC)
        today = now.astimezone(MARKET_TIME_ZONE).date()
        day = await self._market_day(today)
        if day is None:
            return {"status": "calendar_unavailable", "ran": []}
        if not isinstance(day, MarketDay):
            return {"status": "market_closed", "ran": []}
        synced = await self._shared_sync(day, now, may_start)
        if not self._users.still_eligible(user_id):
            raise PausedError
        return await self._run_user(
            user_id, day, now, may_start, synced not in NOT_READY
        )

    def _budget(self) -> MayStart:
        started = self._monotonic()

        def may_start() -> bool:
            elapsed = self._monotonic() - started
            return elapsed + self._unit_budget <= self._soft_deadline

        return may_start

    async def _market_day(self, today: date) -> MarketDay | bool | None:
        """The day's session; None when the calendar fails, False when closed."""
        try:
            sessions = await self._calendar.sessions(today - CALENDAR_LOOKBACK, today)
        except Exception:
            return None
        session = next((item for item in sessions if item.day == today), None)
        previous = max(
            (item.day for item in sessions if item.day < today), default=None
        )
        if session is None or previous is None:
            return False
        return MarketDay(today, previous, session)

    async def _shared_sync(
        self, day: MarketDay, now: datetime, may_start: MayStart
    ) -> str | None:
        if self._sync is None:
            return None
        if not may_start():
            return "deferred"
        try:
            return await self._sync(day, now, may_start)
        except Exception:
            return "failed"


def _runs(result: Detail) -> list[tuple[str, str]]:
    ran = result.get("ran")
    runs = ran if isinstance(ran, list) else []
    return [(str(run["job"]), str(run["status"])) for run in runs]


def _job_counts(jobs: Counter[tuple[str, str]]) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}
    for (job, status), count in sorted(jobs.items()):
        counts.setdefault(job, {})[status] = count
    return counts
