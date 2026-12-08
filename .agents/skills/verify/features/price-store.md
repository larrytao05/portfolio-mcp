# Daily price store

No dashboard surface yet: this is a backend check, not a browser journey.

## Sub-features

- `universe`: fixed ETF and large-cap list in `universe_symbols`, with asset class and 60-session average dollar volume.
- `backfill`: `python -m portfolio_mcp.price_backfill` upserts raw daily OHLCV plus dividend- and split-adjusted close from Alpaca into `daily_bars`.
- `frozen-fixture`: `tests/fixtures/daily_bars_2023_2024.csv` (EFA, GLD, QQQ, SPY, TLT; 502 sessions each) for backtest checks.

## How to verify

Bind the paper secrets as for the [Alpaca paper launch](../SKILL.md#alpaca-paper-launch), then run:

```sh
uv run python .agents/skills/verify/scripts/verify_price_store.py
```

It backfills the whole universe from 2016 twice into a new scratch SQLite database that it deletes afterwards. It reads market data only and never touches orders or the user's database. Record each printed line in the summary:

- `backfill`: every universe symbol returned bars.
- `idempotent`: the second run inserts and updates nothing.
- `history`: every symbol has at least 2,500 sessions starting in the first week of 2016.
- `fresh`: the latest stored session is within five days.
- `fixture-raw`: raw OHLCV for the frozen window equals the fixture exactly.
- `fixture-adjusted`: reports how far adjusted closes have moved since the fixture was frozen.

Exit 0 with `RESULT: PASS` passes; exit 2 is `BLOCKED` (missing secrets).

## Gotchas

- Only completed sessions are stored; today's bar appears on the next day's run.
- Adjusted closes are restated by Alpaca after each dividend or split, so a rerun on a later day can report `updated` rows, and `fixture-adjusted` drift grows slowly. Raw differences are a real failure.
- Do not regenerate the fixture to make a check pass. It is frozen so backtest results stay comparable; replace it only on request, with `--symbols ... --start ... --end ... --export`.
- Adding a symbol to `UNIVERSE` that lacks 2016 history fails `history`; adjust the check deliberately.
