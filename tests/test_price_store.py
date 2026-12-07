from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select

from portfolio_mcp import price_backfill
from portfolio_mcp.alpaca_daily_bars import AlpacaDailyBarProvider
from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.database import Database
from portfolio_mcp.price_store import (
    UNIVERSE,
    DailyBar,
    backfill_daily_bars,
    read_bars_csv,
    read_daily_bars,
    write_bars_csv,
)
from portfolio_mcp.provider import ProviderResponseError
from portfolio_mcp.schema import DailyBarRecord, UniverseSymbolRecord

FIXTURE = Path(__file__).parent / "fixtures" / "daily_bars_2023_2024.csv"
NOW = datetime(2026, 12, 7, 20, tzinfo=UTC)


def bar(symbol, day, close="100", adjusted="99.5", volume=1000):
    return DailyBar(
        symbol,
        date.fromisoformat(day),
        Decimal("99"),
        Decimal("101"),
        Decimal("98"),
        Decimal(close),
        volume,
        Decimal(adjusted),
        "fake",
    )


class FakeProvider:
    def __init__(self, bars):
        self.bars = bars
        self.calls = []

    def get_daily_bars(self, symbols, start, end):
        self.calls.append(tuple(symbols))
        return {
            symbol: [b for b in self.bars.get(symbol, []) if start <= b.bar_date <= end]
            for symbol in symbols
        }


def database(tmp_path):
    return Database(f"sqlite:///{tmp_path / 'prices.sqlite'}", clock=lambda: NOW)


def count(db):
    with db.sessions() as session:
        return session.scalar(select(func.count()).select_from(DailyBarRecord))


def test_backfill_is_idempotent_and_updates_changed_adjustments(tmp_path):
    db = database(tmp_path)
    bars = {"SPY": [bar("SPY", "2024-01-02"), bar("SPY", "2024-01-03", "102")]}
    start, end = date(2024, 1, 1), date(2024, 1, 31)

    first = backfill_daily_bars(db, FakeProvider(bars), start, end, ["SPY"])
    second = backfill_daily_bars(db, FakeProvider(bars), start, end, ["SPY"])
    bars["SPY"][0] = bar("SPY", "2024-01-02", adjusted="99.25")
    third = backfill_daily_bars(db, FakeProvider(bars), start, end, ["SPY"])

    assert (first.inserted, first.updated, first.unchanged) == (2, 0, 0)
    assert (second.inserted, second.updated, second.unchanged) == (0, 0, 2)
    assert (third.inserted, third.updated, third.unchanged) == (0, 1, 1)
    assert count(db) == 2
    assert read_daily_bars(db, "SPY") == bars["SPY"]


def test_date_limited_backfill_restates_older_adjusted_closes(tmp_path):
    db = database(tmp_path)
    days = ["2024-01-02", "2024-01-03", "2024-01-04"]
    bars = {"SPY": [bar("SPY", day) for day in days]}
    backfill_daily_bars(
        db, FakeProvider(bars), date(2024, 1, 1), date(2024, 1, 4), ["SPY"]
    )
    bars["SPY"] = [bar("SPY", day, adjusted="98") for day in days]
    bars["SPY"].append(bar("SPY", "2024-01-05", adjusted="100"))

    result = backfill_daily_bars(
        db, FakeProvider(bars), date(2024, 1, 5), date(2024, 1, 5), ["SPY"]
    )

    assert (result.inserted, result.updated, result.unchanged) == (1, 3, 0)
    assert read_daily_bars(db, "SPY") == bars["SPY"]


def test_date_limited_backfill_leaves_unrestated_history_alone(tmp_path):
    db = database(tmp_path)
    bars = {"SPY": [bar("SPY", "2024-01-02"), bar("SPY", "2024-01-03")]}
    backfill_daily_bars(
        db, FakeProvider(bars), date(2024, 1, 1), date(2024, 1, 3), ["SPY"]
    )
    bars["SPY"].append(bar("SPY", "2024-01-05"))
    provider = FakeProvider(bars)

    result = backfill_daily_bars(
        db, provider, date(2024, 1, 5), date(2024, 1, 5), ["SPY"]
    )

    assert (result.inserted, result.updated, result.unchanged) == (1, 0, 1)
    assert len(provider.calls) == 1


def test_date_limited_backfill_reports_a_symbol_with_no_bars_in_range(tmp_path):
    db = database(tmp_path)
    bars = {"SPY": [bar("SPY", "2024-01-02")]}
    backfill_daily_bars(
        db, FakeProvider(bars), date(2024, 1, 1), date(2024, 1, 2), ["SPY"]
    )

    result = backfill_daily_bars(
        db, FakeProvider(bars), date(2024, 1, 5), date(2024, 1, 5), ["SPY"]
    )

    assert result.missing_symbols == ("SPY",)
    assert (result.inserted, result.updated, result.unchanged) == (0, 0, 0)


def test_export_refuses_a_non_csv_path(tmp_path, monkeypatch):
    target = tmp_path / "prices.sqlite"
    target.write_text("data")
    monkeypatch.setenv("PORTFOLIO_DATABASE_URL", f"sqlite:///{tmp_path / 'db.sqlite'}")
    monkeypatch.setattr(
        price_backfill, "AlpacaDailyBarProvider", lambda settings: FakeProvider({})
    )
    monkeypatch.setattr(
        price_backfill.AlpacaMarketDataSettings, "from_environment", lambda: None
    )

    with pytest.raises(SystemExit):
        price_backfill.main(["--symbols", "SPY", "--export", str(target)])

    assert target.read_text() == "data"


def test_backfill_seeds_universe_and_reports_missing_symbols(tmp_path):
    db = database(tmp_path)
    provider = FakeProvider(
        {"SPY": [bar("SPY", "2024-01-02"), bar("SPY", "2024-01-03", "102", "1", 3000)]}
    )

    result = backfill_daily_bars(db, provider, date(2024, 1, 1), date(2024, 1, 31))

    assert result.symbols == len(UNIVERSE)
    assert set(result.missing_symbols) == set(UNIVERSE) - {"SPY"}
    assert all(len(call) <= 10 for call in provider.calls)
    with db.sessions() as session:
        records = {r.symbol: r for r in session.scalars(select(UniverseSymbolRecord))}
    assert set(records) == set(UNIVERSE)
    assert records["SPY"].asset_class == "etf"
    assert records["AAPL"].asset_class == "equity"
    assert records["SPY"].avg_dollar_volume == Decimal("203000.00")
    assert records["AAPL"].avg_dollar_volume is None
    assert all(record.active for record in records.values())


def test_backfill_rejects_symbols_outside_the_universe(tmp_path):
    with pytest.raises(ValueError, match="outside the universe"):
        backfill_daily_bars(
            database(tmp_path),
            FakeProvider({}),
            date(2024, 1, 1),
            date(2024, 1, 2),
            ["NOPE"],
        )


def test_frozen_fixture_round_trips_through_the_store(tmp_path):
    bars = read_bars_csv(FIXTURE)
    symbols = sorted({b.symbol for b in bars})
    by_symbol = {s: [b for b in bars if b.symbol == s] for s in symbols}
    db = database(tmp_path)

    backfill_daily_bars(
        db, FakeProvider(by_symbol), date(2023, 1, 1), date(2024, 12, 31), symbols
    )

    assert symbols == ["EFA", "GLD", "QQQ", "SPY", "TLT"]
    assert all(len(rows) == 502 for rows in by_symbol.values())
    assert by_symbol["SPY"][0].bar_date == date(2023, 1, 3)
    assert by_symbol["SPY"][-1].bar_date == date(2024, 12, 31)
    stored = [b for s in symbols for b in read_daily_bars(db, s)]
    assert stored == [b for s in symbols for b in by_symbol[s]]
    copy = tmp_path / "copy.csv"
    write_bars_csv(copy, stored)
    assert copy.read_bytes() == FIXTURE.read_bytes()


class Http:
    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def request(self, url, headers):
        self.urls.append(url)
        query = parse_qs(urlparse(url).query)
        pages = self.pages[query["adjustment"][0]]
        return 200, pages[int(query.get("page_token", ["0"])[0])]


def raw_bar(day, close="100", volume: object = 1000):
    return {
        "t": f"{day}T05:00:00Z",
        "o": "99",
        "h": "101",
        "l": "98",
        "c": close,
        "v": volume,
    }


def alpaca(http):
    return AlpacaDailyBarProvider(
        AlpacaMarketDataSettings("synthetic-key", "synthetic-secret"),
        http_client=http,
        clock=lambda: NOW,
    )


def test_alpaca_provider_pairs_raw_bars_with_adjusted_closes_across_pages():
    http = Http(
        {
            "raw": [
                {"bars": {"SPY": [raw_bar("2024-01-02")]}, "next_page_token": "1"},
                {"bars": {"SPY": [raw_bar("2024-01-03", "100.5")]}},
            ],
            "all": [
                {
                    "bars": {
                        "SPY": [
                            raw_bar("2024-01-02", "98.1234"),
                            raw_bar("2024-01-03", "98.6"),
                        ]
                    }
                }
            ],
        }
    )

    bars = alpaca(http).get_daily_bars(["SPY"], date(2024, 1, 1), date(2027, 1, 1))

    assert [(b.bar_date, b.close, b.adjusted_close) for b in bars["SPY"]] == [
        (date(2024, 1, 2), Decimal("100"), Decimal("98.1234")),
        (date(2024, 1, 3), Decimal("100.5"), Decimal("98.6")),
    ]
    assert bars["SPY"][0].source == "alpaca_sip_daily"
    query = parse_qs(urlparse(http.urls[0]).query)
    assert query["timeframe"] == ["1Day"]
    assert query["end"] == ["2026-12-06"]
    assert len(http.urls) == 3


@pytest.mark.parametrize(
    "raw, adjusted",
    [
        ([raw_bar("2024-01-02")], []),
        ([raw_bar("2024-01-02"), raw_bar("2024-01-02")], [raw_bar("2024-01-02")]),
        ([raw_bar("2024-01-02", "150")], [raw_bar("2024-01-02")]),
        ([raw_bar("2024-01-02", volume="1.5")], [raw_bar("2024-01-02")]),
        ([raw_bar("2023-12-29")], [raw_bar("2023-12-29")]),
    ],
)
def test_alpaca_provider_rejects_malformed_bars(raw, adjusted):
    http = Http({"raw": [{"bars": {"SPY": raw}}], "all": [{"bars": {"SPY": adjusted}}]})
    with pytest.raises(ProviderResponseError):
        alpaca(http).get_daily_bars(["SPY"], date(2024, 1, 1), date(2024, 1, 31))
