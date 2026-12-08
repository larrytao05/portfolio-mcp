#!/usr/bin/env python3
"""Backfill daily bars from Alpaca paper into a scratch database and check them."""

import os
import shutil
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from portfolio_mcp.alpaca_daily_bars import AlpacaDailyBarProvider  # noqa: E402
from portfolio_mcp.config import (  # noqa: E402
    ALPACA_PAPER_URL,
    AlpacaMarketDataSettings,
)
from portfolio_mcp.database import Database  # noqa: E402
from portfolio_mcp.price_store import (  # noqa: E402
    DEFAULT_START,
    UNIVERSE,
    backfill_daily_bars,
    read_bars_csv,
    read_daily_bars,
)

FIXTURE = ROOT / "tests/fixtures/daily_bars_2023_2024.csv"
KEYS = ("ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY")
MIN_BARS = 2500


def main() -> int:
    if any(not os.environ.get(name) for name in KEYS):
        print("BLOCKED: bind ALPACA_PAPER_API_KEY and ALPACA_PAPER_SECRET_KEY")
        return 2
    settings = AlpacaMarketDataSettings(
        os.environ[KEYS[0]], os.environ[KEYS[1]], ALPACA_PAPER_URL
    )
    scratch = Path(tempfile.mkdtemp(prefix="price-store-verify-"))
    failures: list[str] = []

    def check(name: str, passed: bool, detail: str) -> None:
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")
        if not passed:
            failures.append(name)

    try:
        database = Database(f"sqlite:///{scratch / 'prices.sqlite'}")
        provider = AlpacaDailyBarProvider(settings)
        end = datetime.now(UTC).date()
        first = backfill_daily_bars(database, provider, DEFAULT_START, end)
        second = backfill_daily_bars(database, provider, DEFAULT_START, end)
        check(
            "backfill",
            first.inserted > 0 and not first.missing_symbols,
            f"{first.symbols} symbols, {first.inserted} bars inserted, "
            f"missing={','.join(first.missing_symbols) or 'none'}",
        )
        check(
            "idempotent",
            (second.inserted, second.updated, second.unchanged)
            == (0, 0, first.inserted),
            f"rerun inserted={second.inserted} updated={second.updated} "
            f"unchanged={second.unchanged}",
        )
        stored = {symbol: read_daily_bars(database, symbol) for symbol in UNIVERSE}
        short = {s: len(bars) for s, bars in stored.items() if len(bars) < MIN_BARS}
        oldest = max(bars[0].bar_date for bars in stored.values() if bars)
        check(
            "history",
            not short and oldest <= date(2016, 1, 8),
            f"every symbol starts by {oldest}; fewer than {MIN_BARS} bars: "
            f"{short or 'none'}",
        )
        latest = min(bars[-1].bar_date for bars in stored.values() if bars)
        check(
            "fresh",
            (end - latest).days <= 5,
            f"oldest latest bar across symbols is {latest}",
        )
        frozen = read_bars_csv(FIXTURE)
        by_key = {
            (bar.symbol, bar.bar_date): bar
            for symbol in {bar.symbol for bar in frozen}
            for bar in stored[symbol]
        }
        raw = ("open", "high", "low", "close", "volume")
        raw_diffs = [
            bar
            for bar in frozen
            if (bar.symbol, bar.bar_date) not in by_key
            or any(
                getattr(by_key[bar.symbol, bar.bar_date], field) != getattr(bar, field)
                for field in raw
            )
        ]
        check(
            "fixture-raw",
            not raw_diffs,
            f"{len(frozen)} frozen bars, {len(raw_diffs)} raw OHLCV differences",
        )
        drift = max(
            (
                abs(
                    by_key[bar.symbol, bar.bar_date].adjusted_close / bar.adjusted_close
                    - 1
                )
                for bar in frozen
                if (bar.symbol, bar.bar_date) in by_key
            ),
            default=None,
        )
        check(
            "fixture-adjusted",
            drift is not None and drift < 0.25,
            f"largest adjusted_close drift from the frozen fixture: {drift:.4%}"
            if drift is not None
            else "no overlapping bars",
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print("RESULT:", "FAIL " + ",".join(failures) if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
