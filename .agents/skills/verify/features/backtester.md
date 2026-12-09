# Backtester

No dashboard surface yet: this is a backend check, not a browser journey. Run it when `portfolio_mcp/backtest/`, `price_store.py`, the `backtest_runs` table or the frozen bar fixture changes.

## Sub-features

- `replay`: `portfolio_mcp/backtest/engine.py` steps one session at a time. A strategy decides after each close from a `MarketView` of bars up to that day; orders fill at the next session's open on dividend- and split-adjusted prices, each paying slippage (default 5 bps) and a fee (default 1 bps).
- `look-ahead`: asking the view for a later date raises `LookAheadError`; the run is not recorded.
- `runs`: `run_backtest` stores one `backtest_runs` row per run with annual return, maximum drawdown, Sharpe ratio, annual turnover, the equity curve, and the same figures for buy-and-hold SPY.
- `trials`: `trial_number` counts every recorded run of a strategy name, whatever its parameters.
- `holdout`: sessions from `HOLDOUT_START` (2025-01-01) are refused unless the run passes `holdout=True` (`--holdout`), and the row is flagged. A holdout run must start on or after `HOLDOUT_START`, so in-sample sessions never count toward holdout results.
- `cli`: `uv run python -m portfolio_mcp.backtest --strategy buy_and_hold --start 2023-01-01 --end 2024-12-31` against the configured database.

## How to verify

```sh
uv run python .agents/skills/verify/scripts/verify_backtester.py
```

It loads the frozen fixture into a new scratch SQLite database that it deletes afterwards. It needs no secrets, reads no market data and never touches orders or the user's database. Record each printed line in the summary:

- `golden`: buy-and-hold SPY over 2023 to 2024 returns exactly `0.571730`, equal to the return the script recomputes by hand from the fixture.
- `metrics`: annual return, drawdown, Sharpe and turnover are present.
- `costs`: the same run without fee and slippage returns more.
- `benchmark`: a QQQ run carries the SPY run's figures as its benchmark.
- `deterministic`: a repeated run has the same metrics and equity curve.
- `trials`: four recorded runs give trial number 4.
- `look-ahead`: a strategy that reads tomorrow's bar is rejected and nothing is recorded.
- `holdout`: a window reaching 2025 is rejected without the holdout flag, and a holdout run starting before 2025 is rejected.

Exit 0 with `RESULT: PASS` passes. `backtest_runs` is a new table, so also run the [Postgres suite](hosting.md#both-databases) for any change to it.

## Gotchas

- The golden return depends on the frozen fixture's adjusted closes. Do not regenerate the fixture or edit the golden figure to make the check pass; a different figure means the fill, cost or adjustment rules changed.
- Every symbol a strategy names, plus SPY, needs a stored bar on every session of the window, where the sessions are the dates any stored symbol has a bar; a gap rejects the run instead of filling forward. A date missing from the whole store cannot be detected.
- The decision on the last session is never filled, and the first session is always all cash.
- A holdout run is still counted as a trial. Repeated holdout runs of one strategy defeat the holdout; the count makes that visible but does not block it.
