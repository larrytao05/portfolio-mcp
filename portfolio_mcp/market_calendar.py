from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Protocol
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from portfolio_mcp.provider import ProviderResponseError, ProviderUnavailableError

MARKET_TIME_ZONE = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class MarketSession:
    day: date
    open_at: datetime
    close_at: datetime


class MarketCalendar(Protocol):
    async def sessions(self, start: date, end: date) -> list[MarketSession]: ...


class CalendarSource(Protocol):
    async def get_calendar(self, start: date, end: date) -> object: ...


def _session(day: date, opens: time, closes: time) -> MarketSession:
    return MarketSession(
        day,
        datetime.combine(day, opens, MARKET_TIME_ZONE),
        datetime.combine(day, closes, MARKET_TIME_ZONE),
    )


class AlpacaMarketCalendar:
    def __init__(self, source: CalendarSource) -> None:
        self._source = source

    async def sessions(self, start: date, end: date) -> list[MarketSession]:
        body = await self._source.get_calendar(start, end)
        if not isinstance(body, list):
            raise ProviderResponseError("Alpaca returned an invalid calendar")
        try:
            sessions = [
                _session(
                    date.fromisoformat(row["date"]),
                    time.fromisoformat(row["open"]),
                    time.fromisoformat(row["close"]),
                )
                for row in body
                if isinstance(row, Mapping)
            ]
        except (KeyError, TypeError, ValueError):
            raise ProviderResponseError("Alpaca returned an invalid calendar") from None
        if len(sessions) != len(body) or any(
            not start <= session.day <= end or session.open_at >= session.close_at
            for session in sessions
        ):
            raise ProviderResponseError("Alpaca returned an invalid calendar")
        return sorted(sessions, key=lambda session: session.day)


class WeekdayMarketCalendar:
    """Offline calendar for fixture runs: every weekday, 09:30 to 16:00 New York."""

    async def sessions(self, start: date, end: date) -> list[MarketSession]:
        days = (start + timedelta(days=n) for n in range((end - start).days + 1))
        return [
            _session(day, time(9, 30), time(16, 0)) for day in days if day.weekday() < 5
        ]


class UnavailableMarketCalendar:
    async def sessions(self, start: date, end: date) -> list[MarketSession]:
        raise ProviderUnavailableError("Market calendar is not configured")


def calendar_path(start: date, end: date) -> str:
    return "calendar?" + urlencode({"start": start.isoformat(), "end": end.isoformat()})
