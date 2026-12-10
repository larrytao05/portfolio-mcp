# Strategies

## Sub-features

- `strategies-list`: every shipped strategy (`buy_and_hold`, `moving_average_trend`) plus every strategy id that has a mandate or a backtest run, with its mandate status and counts; one is always selected.
- `strategies-mandate`: each mandate of the selected strategy with its account, environment, allowed symbols and limits.
- `strategies-backtest`: the selected persisted run charted against SPY in equity, date inspection, run picker and metrics.
- `strategies-run-backtest`: the **Run backtest** form of a shipped strategy: bounded settings, dates before the holdout, starting cash and costs; a run is recorded by the real backtester and charted; a rejected run shows the reason and records nothing.
- `strategies-states`: a shipped strategy with no data, a strategy with no mandate, a strategy with no backtest, loading and failed loads.

## Setup

An unseeded run proves that shipped strategies are listed with no data. For data, seed a fixture run (default or `--history`, never `--paper`):

```sh
uv run python .agents/skills/verify/scripts/seed_desk.py RUN_DIR
```

It refreshes the fixture portfolio, creates one enabled `buy_and_hold` mandate on the first account through `POST /api/mandates`, loads the frozen bars from `tests/fixtures/daily_bars_2023_2024.csv` and persists three `buy_and_hold` runs with the real backtester (SPY 2023-2024, QQQ 2023-2024, QQQ 2024), then confirms a bot token gets 403 on `GET` `/api/strategies`, `/api/backtest-runs`, `/api/backtest-runs/1` and `/api/performance`, and on `POST /api/backtest-runs`. Record its exit code and printed line. Running `check_mandates.py` as well adds a disabled `verify-1` mandate with no backtest.

## How to get to it (user POV)

Click **Strategies** in **Primary navigation**; it opens the collapsed **Strategies** panel.

## Driving it with browser automation

1. On an unseeded run confirm **Strategy list** holds exactly `buy_and_hold` and `moving_average_trend`, each **Backtest only** with `0 mandates · 0 backtest runs`, the selected one shows its description, **No mandate has been created for this strategy yet.**, **No backtest has been run for this strategy yet.**, the **Run backtest** form, and no chart or metrics.
2. After seeding, reload. Confirm `buy_and_hold` (pressed, **Mandate enabled**, `1 mandate · 3 backtest runs`) in **Strategy list**, and no sample-data note anywhere.
3. In the **Mandate for Fidelity Roth IRA ••••9046** region confirm Environment `fixture`, Allowed symbols `QQQ, SPY`, Max position weight `0.5`, Max daily notional `$1000`, Max daily orders `2`, Max daily loss `3%`, Max drawdown `10%`, **Market hours only**. These must equal `GET /api/mandates`.
4. Confirm the chart image **buy_and_hold backtest equity against SPY** draws two lines (`path[data-series="strategy"]` solid, `path[data-series="benchmark"]` dashed). The newest run (#3, `2024-01-02 to 2024-12-31`, `symbol=QQQ`) is selected; the readout starts on `2024-12-31` with `buy_and_hold 128511.92` and `SPY 126107.12`.
5. Move **Inspect backtest date** with the arrow keys and confirm the readout date and both values change.
6. In **Backtest metrics** confirm Total return `28.51%`, SPY return `26.11%`, Excess over SPY `2.40%`, Sharpe ratio `1.50`, Max drawdown `13.56%`, Trades `1`, Costs `1 bps fee · 5 bps slippage`, Trial `#3`. Compare with `GET /api/backtest-runs?strategy=buy_and_hold`.
7. Set **Backtest run** to `#1`. Confirm Parameters `symbol=SPY`, Total return and SPY return both `57.17%`, Excess `0.00%`, and both readout values `157173.05`: buy-and-hold SPY must match its own benchmark.
8. If `check_mandates.py` ran, click `verify-1`. Confirm its **Mandate disabled** badge, its mandate, and **No backtest has been run for this strategy yet.** with no chart or metrics.
9. Click `moving_average_trend`. Confirm its description, **Backtest only**, no chart, and the **Run backtest** form with Symbols `SPY,QQQ,EFA,TLT,GLD`, Moving average days `200` (min 20, max 250), End date `2024-12-31` (also its max), Starting cash `100000`, Fee `1`, Slippage `5`. Set Moving average days `50` and Start date `2023-01-01`, then click **Run backtest**. Confirm **Recorded trial #1.**, the list shows `0 mandates · 1 backtest run`, the chart **moving_average_trend backtest equity against SPY** draws two lines, and **Backtest metrics** shows Parameters `lookback_days=50, symbols_csv=SPY,QQQ,EFA,TLT,GLD`, Trial `#1`, and the same values as `GET /api/backtest-runs?strategy=moving_average_trend`. Run it again unchanged: Trial `#2`, identical metrics, and a **Backtest run** picker with both.
10. Rejections: the browser blocks an End date after `2024-12-31` and Moving average days outside 20 to 250 without a request. Set Symbols to `SPY,NOPE` and submit: **Backtest not run: Not in the universe: NOPE**, and the run count does not change. `POST /api/backtest-runs` with `end_date` `2025-01-01` returns 422 naming the holdout, and with no owner credential on a hosted run 401.
11. At 375×900 confirm the list stacks above the detail and the document does not widen. Confirm the other panels are still collapsed and the common path is unaffected.

## Gotchas

- The data comes from `GET /api/strategies`, `GET /api/backtest-runs?strategy=` and `GET /api/backtest-runs/{id}` (`portfolio_mcp/desk_views.py`), all owner-only: they are absent from `ROUTE_SCOPES`, so bot tokens are refused. A strategy outside the shipped registry has no description or form; the page shows its id.
- `POST /api/backtest-runs` only simulates over stored bars through `run_backtest`: it takes no `holdout` or `strategy_id` field, and it cannot place an order. A run on an unseeded database is rejected with **No stored bars**.
- Metrics and curve values are strings persisted by the run; the browser only draws and formats them. A metric computed in the browser is a defect.
- Backtests are hypothetical and the bars are a frozen fixture; the expected values above change only if the fixture CSV or backtester changes.
- Failed and loading states have no fixture trigger; `StrategiesSection.test.tsx` covers them and must be labeled as component evidence.
- Scope metric assertions to **Backtest metrics**; the overview and Performance also have metric grids.
