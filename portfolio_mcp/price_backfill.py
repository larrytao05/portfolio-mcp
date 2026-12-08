import argparse
from datetime import UTC, date, datetime
from pathlib import Path

from portfolio_mcp.alpaca_daily_bars import AlpacaDailyBarProvider
from portfolio_mcp.bootstrap import create_database_url
from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.database import Database
from portfolio_mcp.price_store import (
    DEFAULT_START,
    backfill_daily_bars,
    read_daily_bars,
    write_bars_csv,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill adjusted daily bars for the fixed universe from Alpaca."
    )
    parser.add_argument("--start", type=date.fromisoformat, default=DEFAULT_START)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--symbols", help="Comma-separated subset of the universe")
    parser.add_argument(
        "--export", type=Path, help="Also write the selected stored bars to this CSV"
    )
    args = parser.parse_args(argv)
    end = args.end or datetime.now(UTC).date()
    symbols = args.symbols.split(",") if args.symbols else None
    if args.export and symbols is None:
        parser.error("--export requires --symbols")
    if args.export and args.export.suffix != ".csv":
        parser.error("--export must name a .csv file")
    database = Database(create_database_url())
    provider = AlpacaDailyBarProvider(AlpacaMarketDataSettings.from_environment())
    result = backfill_daily_bars(database, provider, args.start, end, symbols)
    print(
        f"symbols={result.symbols} inserted={result.inserted} "
        f"updated={result.updated} unchanged={result.unchanged} "
        f"missing={','.join(result.missing_symbols) or 'none'}"
    )
    if args.export:
        rows = write_bars_csv(
            args.export,
            (
                bar
                for symbol in symbols or ()
                for bar in read_daily_bars(database, symbol, args.start, end)
            ),
        )
        print(f"exported={rows} path={args.export}")
    return 1 if result.missing_symbols else 0


if __name__ == "__main__":
    raise SystemExit(main())
