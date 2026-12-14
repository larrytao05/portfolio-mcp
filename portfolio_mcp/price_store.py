import csv
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from sqlalchemy import func, select

from portfolio_mcp.database import Database
from portfolio_mcp.schema import DailyBarRecord, UniverseSymbolRecord
from portfolio_mcp.tenancy import ScopedDatabase

ETFS = (
    "SPY", "QQQ", "IWM", "DIA", "VTI", "EFA", "EEM", "VEA", "VWO",
    "TLT", "IEF", "SHY", "BIL", "AGG", "LQD", "HYG", "GLD", "SLV", "VNQ",
    "XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLU", "XLB",
)  # fmt: skip
LARGE_CAPS = (
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "BRK.B", "JPM", "V", "MA",
    "UNH", "XOM", "JNJ", "PG", "HD", "COST", "WMT", "LLY", "AVGO", "TSLA",
)  # fmt: skip
UNIVERSE: Mapping[str, str] = {
    **{symbol: "etf" for symbol in ETFS},
    **{symbol: "equity" for symbol in LARGE_CAPS},
}
DEFAULT_START = date(2016, 1, 4)
DOLLAR_VOLUME_WINDOW = 60
CSV_FIELDS = (
    "symbol",
    "bar_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "adjusted_close",
    "source",
)


@dataclass(frozen=True)
class DailyBar:
    symbol: str
    bar_date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    adjusted_close: Decimal
    source: str


class DailyBarProvider(Protocol):
    def get_daily_bars(
        self, symbols: Sequence[str], start: date, end: date
    ) -> Mapping[str, Sequence[DailyBar]]: ...


@dataclass(frozen=True)
class BackfillResult:
    symbols: int
    inserted: int
    updated: int
    unchanged: int
    missing_symbols: tuple[str, ...]
    complete: bool = True


AnyDatabase = Database | ScopedDatabase


def backfill_daily_bars(
    database: AnyDatabase,
    provider: DailyBarProvider,
    start: date,
    end: date,
    symbols: Sequence[str] | None = None,
    batch_size: int = 10,
    keep_going: Callable[[], bool] | None = None,
) -> BackfillResult:
    if start > end:
        raise ValueError("Backfill start must not be after end")
    selected = list(UNIVERSE) if symbols is None else list(symbols)
    unknown = [symbol for symbol in selected if symbol not in UNIVERSE]
    if unknown:
        raise ValueError(f"Symbols outside the universe: {', '.join(unknown)}")
    sync_universe(database)
    inserted = updated = unchanged = 0
    missing: list[str] = []
    complete = True
    for offset in range(0, len(selected), batch_size):
        if keep_going is not None and not keep_going():
            complete = False
            break
        batch = selected[offset : offset + batch_size]
        anchors = _anchors(database, batch, start)
        fetch_start = min([start, *(anchor.bar_date for anchor in anchors.values())])
        fetched = provider.get_daily_bars(batch, fetch_start, end)
        for symbol in batch:
            anchor = anchors.get(symbol)
            first = anchor.bar_date if anchor else start
            bars = [bar for bar in fetched.get(symbol, ()) if bar.bar_date >= first]
            if not any(bar.bar_date >= start for bar in bars):
                missing.append(symbol)
                continue
            if anchor and _restated(anchor, bars[0]):
                earlier = provider.get_daily_bars(
                    [symbol], _first_stored(database, symbol), first - timedelta(days=1)
                ).get(symbol, ())
                bars = [*earlier, *bars]
            counts = upsert_daily_bars(database, symbol, bars)
            inserted += counts[0]
            updated += counts[1]
            unchanged += counts[2]
    return BackfillResult(
        len(selected), inserted, updated, unchanged, tuple(missing), complete
    )


def _anchors(
    database: AnyDatabase, symbols: Sequence[str], start: date
) -> dict[str, DailyBar]:
    """Latest stored bar before start, used to detect restated adjusted closes."""
    latest = (
        select(DailyBarRecord.symbol, func.max(DailyBarRecord.bar_date).label("day"))
        .where(DailyBarRecord.symbol.in_(symbols), DailyBarRecord.bar_date < start)
        .group_by(DailyBarRecord.symbol)
        .subquery()
    )
    with database.sessions() as session:
        return {
            record.symbol: _bar(record)
            for record in session.scalars(
                select(DailyBarRecord).join(
                    latest,
                    (DailyBarRecord.symbol == latest.c.symbol)
                    & (DailyBarRecord.bar_date == latest.c.day),
                )
            )
        }


def _first_stored(database: AnyDatabase, symbol: str) -> date:
    with database.sessions() as session:
        return session.scalars(
            select(func.min(DailyBarRecord.bar_date)).where(
                DailyBarRecord.symbol == symbol
            )
        ).one()


def _restated(anchor: DailyBar, fetched: DailyBar) -> bool:
    return (
        fetched.bar_date == anchor.bar_date
        and fetched.adjusted_close != anchor.adjusted_close
    )


def sync_universe(database: AnyDatabase) -> None:
    now = database.now()
    with database.sessions.begin() as session:
        records = {
            record.symbol: record
            for record in session.scalars(select(UniverseSymbolRecord))
        }
        for symbol, asset_class in UNIVERSE.items():
            record = records.get(symbol)
            if record is None:
                session.add(
                    UniverseSymbolRecord(
                        symbol=symbol,
                        asset_class=asset_class,
                        active=True,
                        updated_at=now,
                    )
                )
            elif not record.active or record.asset_class != asset_class:
                record.active, record.asset_class, record.updated_at = (
                    True,
                    asset_class,
                    now,
                )
        for symbol, record in records.items():
            if symbol not in UNIVERSE and record.active:
                record.active, record.updated_at = False, now


def upsert_daily_bars(
    database: AnyDatabase, symbol: str, bars: Sequence[DailyBar]
) -> tuple[int, int, int]:
    if any(bar.symbol != symbol for bar in bars):
        raise ValueError("Bars must belong to the requested symbol")
    if len({bar.bar_date for bar in bars}) != len(bars):
        raise ValueError("Bars must have unique dates")
    inserted = updated = unchanged = 0
    with database.sessions.begin() as session:
        existing = {
            record.bar_date: record
            for record in session.scalars(
                select(DailyBarRecord).where(
                    DailyBarRecord.symbol == symbol,
                    DailyBarRecord.bar_date >= min(bar.bar_date for bar in bars),
                    DailyBarRecord.bar_date <= max(bar.bar_date for bar in bars),
                )
            )
        }
        for bar in bars:
            record = existing.get(bar.bar_date)
            if record is None:
                session.add(DailyBarRecord(**_values(bar)))
                inserted += 1
            elif _bar(record) == bar:
                unchanged += 1
            else:
                for key, value in _values(bar).items():
                    setattr(record, key, value)
                updated += 1
        session.flush()
        recent = session.scalars(
            select(DailyBarRecord)
            .where(DailyBarRecord.symbol == symbol)
            .order_by(DailyBarRecord.bar_date.desc())
            .limit(DOLLAR_VOLUME_WINDOW)
        ).all()
        average = sum((row.close * row.volume for row in recent), Decimal(0)) / len(
            recent
        )
        average = average.quantize(Decimal("0.01"))
        universe = session.get(UniverseSymbolRecord, symbol)
        if universe is not None and universe.avg_dollar_volume != average:
            universe.avg_dollar_volume, universe.updated_at = average, database.now()
    return inserted, updated, unchanged


def read_daily_bars(
    database: AnyDatabase,
    symbol: str,
    start: date | None = None,
    end: date | None = None,
) -> list[DailyBar]:
    query = select(DailyBarRecord).where(DailyBarRecord.symbol == symbol)
    if start is not None:
        query = query.where(DailyBarRecord.bar_date >= start)
    if end is not None:
        query = query.where(DailyBarRecord.bar_date <= end)
    with database.sessions() as session:
        return [
            _bar(record)
            for record in session.scalars(query.order_by(DailyBarRecord.bar_date))
        ]


def write_bars_csv(path: Path, bars: Iterable[DailyBar]) -> int:
    count = 0
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(CSV_FIELDS)
        for bar in bars:
            values = _values(bar)
            writer.writerow(
                [
                    values[field].isoformat() if field == "bar_date" else values[field]
                    for field in CSV_FIELDS
                ]
            )
            count += 1
    return count


def read_bars_csv(path: Path) -> list[DailyBar]:
    with path.open(newline="") as handle:
        return [
            DailyBar(
                row["symbol"],
                date.fromisoformat(row["bar_date"]),
                Decimal(row["open"]),
                Decimal(row["high"]),
                Decimal(row["low"]),
                Decimal(row["close"]),
                int(row["volume"]),
                Decimal(row["adjusted_close"]),
                row["source"],
            )
            for row in csv.DictReader(handle)
        ]


def _values(bar: DailyBar) -> dict:
    return {field: getattr(bar, field) for field in CSV_FIELDS}


def _bar(record: DailyBarRecord) -> DailyBar:
    return DailyBar(**{field: getattr(record, field) for field in CSV_FIELDS})
