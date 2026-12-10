import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { BacktestChart } from "./BacktestChart";
import {
  getBacktestRun,
  getBacktestRuns,
  getStrategies,
  type BacktestRun,
  type Mandate,
  type Strategy,
} from "./strategiesApi";

function percent(value: string) {
  return `${value}%`;
}

function signClass(value: string) {
  return value.startsWith("-") ? "negative-value" : "positive-value";
}

function strategyStatus(strategy: Strategy) {
  if (!strategy.mandates.length) return { label: "Backtest only", className: "status-empty" };
  if (strategy.mandates.some((mandate) => mandate.enabled)) return { label: "Mandate enabled", className: "" };
  return { label: "Mandate disabled", className: "status-stale" };
}

function strategySummary(strategy: Strategy) {
  const mandates = strategy.mandates.length === 1 ? "1 mandate" : `${strategy.mandates.length} mandates`;
  const runs = strategy.backtest_run_count === 1 ? "1 backtest run" : `${strategy.backtest_run_count} backtest runs`;
  return `${mandates} · ${runs}`;
}

function MandateTerms({ mandate }: { mandate: Mandate }) {
  return (
    <section className="strategy-mandate" aria-label={`Mandate for ${mandate.account_label ?? mandate.account_id}`}>
      <div className="card-heading">
        <h4>Mandate · {mandate.account_label ?? mandate.account_id}</h4>
        <span className={`status ${mandate.enabled ? "" : "status-stale"}`}>{mandate.enabled ? "Enabled" : "Disabled"}</span>
      </div>
      <dl className="mandate-grid">
        <div><dt>Environment</dt><dd>{mandate.environment}</dd></div>
        <div><dt>Allowed symbols</dt><dd>{mandate.allowed_symbols.join(", ")}</dd></div>
        <div><dt>Max position weight</dt><dd>{mandate.max_position_weight}</dd></div>
        <div><dt>Max daily notional</dt><dd>${mandate.max_daily_notional_usd}</dd></div>
        <div><dt>Max daily orders</dt><dd>{mandate.max_daily_orders}</dd></div>
        <div><dt>Max daily loss</dt><dd>{percent(mandate.max_daily_loss_pct)}</dd></div>
        <div><dt>Max drawdown</dt><dd>{percent(mandate.max_drawdown_pct)}</dd></div>
        <div><dt>Trading window</dt><dd>{mandate.market_hours_only ? "Market hours only" : "Any time"}</dd></div>
      </dl>
    </section>
  );
}

function Metrics({ run }: { run: BacktestRun }) {
  const { metrics, benchmark, benchmark_symbol: symbol } = run;
  return (
    <dl className="metric-grid backtest-metrics" aria-label="Backtest metrics">
      <div><dt>Total return</dt><dd className={signClass(metrics.total_return_pct)}>{percent(metrics.total_return_pct)}</dd></div>
      <div><dt>{symbol} return</dt><dd>{percent(benchmark.total_return_pct)}</dd></div>
      <div><dt>Excess over {symbol}</dt><dd className={signClass(run.excess_return_pct)}>{percent(run.excess_return_pct)}</dd></div>
      <div><dt>Annualized return</dt><dd>{percent(metrics.annual_return_pct)}</dd></div>
      <div><dt>Sharpe ratio</dt><dd>{metrics.sharpe ?? "Not available"}</dd></div>
      <div><dt>Max drawdown</dt><dd>{percent(metrics.max_drawdown_pct)}</dd></div>
      <div><dt>{symbol} max drawdown</dt><dd>{percent(benchmark.max_drawdown_pct)}</dd></div>
      <div><dt>Final equity</dt><dd>{metrics.final_equity}</dd></div>
      <div><dt>Turnover</dt><dd>{metrics.turnover}</dd></div>
      <div><dt>Trades</dt><dd>{run.trade_count}</dd></div>
      <div><dt>Costs</dt><dd>{run.fee_bps} bps fee · {run.slippage_bps} bps slippage</dd></div>
      <div><dt>Parameters</dt><dd>{Object.entries(run.params).map(([name, value]) => `${name}=${String(value)}`).join(", ") || "None"}</dd></div>
      <div><dt>Trial</dt><dd>#{run.trial_number}{run.holdout ? " · holdout" : ""}</dd></div>
    </dl>
  );
}

function RunDetail({ run, strategyId }: { run: BacktestRun; strategyId: string }) {
  const detailQuery = useQuery({
    queryKey: ["backtest-runs", run.id],
    queryFn: () => getBacktestRun(run.id),
  });
  return (
    <>
      {detailQuery.isPending ? <p className="state" role="status">Loading equity curve…</p>
        : detailQuery.isError ? <p className="inline-alert" role="alert">This run's equity curve is unavailable.</p>
        : <BacktestChart run={detailQuery.data.run} strategyName={strategyId} />}
      <Metrics run={run} />
    </>
  );
}

function StrategyDetail({ strategy }: { strategy: Strategy }) {
  const [runId, setRunId] = useState<number | null>(null);
  const runsQuery = useQuery({
    queryKey: ["strategies", strategy.id, "backtest-runs"],
    queryFn: () => getBacktestRuns(strategy.id),
  });
  const runs = runsQuery.data?.runs ?? [];
  const run = runs.find((candidate) => candidate.id === runId) ?? runs[0];
  const status = strategyStatus(strategy);

  return (
    <article className="strategy-detail" aria-label={`${strategy.id} details`}>
      <div className="card-heading">
        <h3>{strategy.id}</h3>
        <span className={`status ${status.className}`}>{status.label}</span>
      </div>
      {strategy.mandates.length
        ? strategy.mandates.map((mandate) => <MandateTerms key={mandate.id} mandate={mandate} />)
        : <p className="state state-empty">No mandate has been created for this strategy yet.</p>}
      <section className="strategy-backtest" aria-label="Backtest">
        <div className="chart-toolbar">
          <h4>Backtest</h4>
          {runs.length > 1 && run && (
            <label className="backtest-run-picker">
              Backtest run
              <select value={run.id} onChange={(event) => setRunId(Number(event.target.value))}>
                {runs.map((candidate) =>
                  <option key={candidate.id} value={candidate.id}>
                    #{candidate.trial_number} · {candidate.start_date} to {candidate.end_date}
                  </option>)}
              </select>
            </label>
          )}
        </div>
        {runsQuery.isPending ? <p className="state" role="status">Loading backtest runs…</p>
          : runsQuery.isError ? <p className="inline-alert" role="alert">Backtest runs are unavailable.</p>
          : !run ? <p className="chart-empty">No backtest has been run for this strategy yet.</p>
          : <RunDetail key={run.id} run={run} strategyId={strategy.id} />}
      </section>
    </article>
  );
}

export function StrategiesSection() {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const strategiesQuery = useQuery({ queryKey: ["strategies"], queryFn: getStrategies });
  const strategies = strategiesQuery.data?.strategies ?? [];
  const selected = strategies.find((strategy) => strategy.id === selectedId) ?? strategies[0];

  return (
    <section id="strategies" className="content-section strategies-section" aria-labelledby="strategies-heading">
      <div className="section-heading">
        <div>
          <h2 id="strategies-heading">Strategies</h2>
          <p className="muted">Each strategy, its mandate, and how it backtests against SPY.</p>
        </div>
        <span className="muted">{strategies.length} strategies</span>
      </div>
      {strategiesQuery.isPending ? <p className="state" role="status">Loading strategies…</p>
        : strategiesQuery.isError ? <p className="inline-alert" role="alert">Strategies are unavailable.</p>
        : !selected ? <p className="state state-empty">No strategies yet. A strategy appears here once it has a mandate or a backtest run.</p>
        : <div className="strategies-layout">
          <ul className="strategy-list" aria-label="Strategy list">
            {strategies.map((strategy) => {
              const status = strategyStatus(strategy);
              return (
                <li key={strategy.id}>
                  <button type="button" className="strategy-card" aria-pressed={strategy.id === selected.id}
                    onClick={() => setSelectedId(strategy.id)}>
                    <span className="strategy-card-heading">
                      <strong>{strategy.id}</strong>
                      <span className={`status ${status.className}`}>{status.label}</span>
                    </span>
                    <span className="muted">{strategySummary(strategy)}</span>
                  </button>
                </li>
              );
            })}
          </ul>
          <StrategyDetail key={selected.id} strategy={selected} />
        </div>}
    </section>
  );
}
