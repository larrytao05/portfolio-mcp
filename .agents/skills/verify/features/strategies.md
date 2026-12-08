# Strategies

## Sub-features

- `strategies-list`: every strategy with its status, summary, universe and rebalance cadence; one is always selected.
- `strategies-mandate`: the selected strategy's objective, universe, benchmark, rebalance and limits.
- `strategies-backtest`: the selected run charted against its benchmark (growth of 100), date inspection, run picker and metrics.
- `strategies-states`: sample-data notice, a strategy with no backtest, loading and failed loads.

## How to get to it (user POV)

Click **Strategies** in **Primary navigation**; it opens the collapsed **Strategies** panel. No portfolio refresh is needed.

## Driving it with browser automation

1. Open the panel from the navigation link. Confirm the **Sample data** note, the count `3 strategies`, and three buttons in **Strategy list**: `Balanced 60/40` (pressed, Paper trading), `Momentum rotation` and `Gold hedge overlay` (Research).
2. In the **Mandate** region confirm the objective, Universe `SPY, TLT`, Benchmark `SPY`, Rebalance and the three limits for `Balanced 60/40`.
3. Confirm the chart image **Balanced 60/40 backtest against SPY, growth of 100** draws two lines (`path[data-series="strategy"]` solid, `path[data-series="benchmark"]` dashed) with a legend naming both. The readout starts on the run's last date, `2024-12-31`, with strategy `128.98` and SPY `158.24`.
4. Move **Inspect backtest date** to its minimum. Confirm the readout shows `2023-01-03` with both series at `100.00`.
5. In **Backtest metrics** confirm Total return `28.98%`, SPY return `58.24%`, Excess over SPY `-29.26%` (negative style), Sharpe ratio `1.26`, Max drawdown `-12.57%` and Trades `48`.
6. Set **Backtest run** to `2024-01-02 to 2024-12-31`. Confirm the caption dates, the readout and Total return `11.57%` change together.
7. Click `Momentum rotation`. Confirm the mandate, chart name and metrics all switch (Total return `19.18%`) and no **Backtest run** picker shows for its single run.
8. Click `Gold hedge overlay`. Confirm its mandate still shows with **No backtest has been run for this strategy yet.** and no chart or metrics.
9. At 375×900 confirm the list stacks above the detail and the document does not widen. Confirm the other panels are still collapsed and the common path is unaffected.

## Gotchas

- Everything here is sample data from `dashboard/src/features/strategies/sampleStrategies.ts` and `sampleBacktestRuns.ts`, served only through `getStrategies` and `getBacktestRuns` in `strategiesApi.ts`. There is no backend route yet, so this page proves the UI, not the backtester, mandates or risk engine. When the real endpoints replace the sample, the note must disappear (`is_sample: false`) and the expected values above must be updated from the fixture run.
- Metrics and curve values are strings reported by the run; the browser only draws and formats them. A metric computed in the browser is a defect.
- Failed and loading states have no fixture trigger while the data is in-process; `StrategiesSection.test.tsx` covers them and must be labeled as component evidence.
- Scope metric assertions to **Backtest metrics**; the overview also has a metric grid.
