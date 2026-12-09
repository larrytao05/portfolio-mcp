import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { BacktestChart } from "./BacktestChart";
import { getBacktestRuns, getStrategies, type BacktestMetrics, type Strategy } from "./strategiesApi";

const statusLabels: Record<Strategy["status"], string> = {
  research: "Research",
  paper: "Paper trading",
  live: "Live",
  paused: "Paused",
};

const statusClasses: Record<Strategy["status"], string> = {
  research: "status-empty",
  paper: "",
  live: "",
  paused: "status-stale",
};

function percent(value: string) {
  return `${value}%`;
}

function signClass(value: string) {
  return value.startsWith("-") ? "negative-value" : "positive-value";
}

function Metrics({ metrics, benchmark }: { metrics: BacktestMetrics; benchmark: string }) {
  return (
    <dl className="metric-grid backtest-metrics" aria-label="Backtest metrics">
      <div><dt>Total return</dt><dd className={signClass(metrics.total_return_pct)}>{percent(metrics.total_return_pct)}</dd></div>
      <div><dt>{benchmark} return</dt><dd>{percent(metrics.benchmark_return_pct)}</dd></div>
      <div><dt>Excess over {benchmark}</dt><dd className={signClass(metrics.excess_return_pct)}>{percent(metrics.excess_return_pct)}</dd></div>
      <div><dt>Annualized return</dt><dd>{percent(metrics.cagr_pct)}</dd></div>
      <div><dt>Annualized volatility</dt><dd>{percent(metrics.volatility_pct)}</dd></div>
      <div><dt>Sharpe ratio</dt><dd>{metrics.sharpe_ratio}</dd></div>
      <div><dt>Max drawdown</dt><dd>{percent(metrics.max_drawdown_pct)}</dd></div>
      <div><dt>{benchmark} max drawdown</dt><dd>{percent(metrics.benchmark_max_drawdown_pct)}</dd></div>
      <div><dt>Trades</dt><dd>{metrics.trades}</dd></div>
    </dl>
  );
}

function StrategyBacktest({ strategy }: { strategy: Strategy }) {
  const [runId, setRunId] = useState<string | null>(null);
  const runsQuery = useQuery({
    queryKey: ["strategies", strategy.id, "backtest-runs"],
    queryFn: () => getBacktestRuns(strategy.id),
  });
  const runs = runsQuery.data?.runs ?? [];
  const run = runs.find((candidate) => candidate.id === runId) ?? runs[0];

  return (
    <article className="strategy-detail" aria-label={`${strategy.name} details`}>
      <div className="card-heading">
        <h3>{strategy.name}</h3>
        <span className={`status ${statusClasses[strategy.status]}`}>{statusLabels[strategy.status]}</span>
      </div>
      <section className="strategy-mandate" aria-label="Mandate">
        <h4>Mandate</h4>
        <p>{strategy.mandate.objective}</p>
        <dl className="mandate-grid">
          <div><dt>Universe</dt><dd>{strategy.mandate.universe.join(", ")}</dd></div>
          <div><dt>Benchmark</dt><dd>{strategy.mandate.benchmark_symbol}</dd></div>
          <div><dt>Rebalance</dt><dd>{strategy.mandate.rebalance}</dd></div>
          {strategy.mandate.limits.map((limit) =>
            <div key={limit.label}><dt>{limit.label}</dt><dd>{limit.value}</dd></div>)}
        </dl>
      </section>
      <section className="strategy-backtest" aria-label="Backtest">
        <div className="chart-toolbar">
          <h4>Backtest</h4>
          {runs.length > 1 && run && (
            <label className="backtest-run-picker">
              Backtest run
              <select value={run.id} onChange={(event) => setRunId(event.target.value)}>
                {runs.map((candidate) =>
                  <option key={candidate.id} value={candidate.id}>{candidate.start_date} to {candidate.end_date}</option>)}
              </select>
            </label>
          )}
        </div>
        {runsQuery.isPending ? <p className="state" role="status">Loading backtest runs…</p>
          : runsQuery.isError ? <p className="inline-alert" role="alert">Backtest runs are unavailable.</p>
          : !run ? <p className="chart-empty">No backtest has been run for this strategy yet.</p>
          : <>
            <BacktestChart key={run.id} run={run} strategyName={strategy.name} />
            <Metrics metrics={run.metrics} benchmark={run.benchmark_symbol} />
          </>}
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
      {strategiesQuery.data?.is_sample && (
        <p className="stale-note" role="note">Sample data. These strategies, mandates and backtests are illustrative until the real tables exist.</p>
      )}
      {strategiesQuery.isPending ? <p className="state" role="status">Loading strategies…</p>
        : strategiesQuery.isError ? <p className="inline-alert" role="alert">Strategies are unavailable.</p>
        : !selected ? <p className="state state-empty">No strategies defined yet.</p>
        : <div className="strategies-layout">
          <ul className="strategy-list" aria-label="Strategy list">
            {strategies.map((strategy) => (
              <li key={strategy.id}>
                <button type="button" className="strategy-card" aria-pressed={strategy.id === selected.id}
                  onClick={() => setSelectedId(strategy.id)}>
                  <span className="strategy-card-heading">
                    <strong>{strategy.name}</strong>
                    <span className={`status ${statusClasses[strategy.status]}`}>{statusLabels[strategy.status]}</span>
                  </span>
                  <span className="strategy-card-summary">{strategy.summary}</span>
                  <span className="muted">{strategy.mandate.universe.join(" · ")} · {strategy.mandate.rebalance}</span>
                </button>
              </li>
            ))}
          </ul>
          <StrategyBacktest key={selected.id} strategy={selected} />
        </div>}
    </section>
  );
}
