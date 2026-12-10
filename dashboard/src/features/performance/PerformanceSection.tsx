import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { getPerformance, type EnvironmentPerformance } from "./performanceApi";

const environmentLabels: Record<string, string> = { paper: "Paper", live: "Live", fixture: "Fixture" };
const LEFT = 24, RIGHT = 876, TOP = 20, EQUITY_BOTTOM = 170, DRAWDOWN_TOP = 195, DRAWDOWN_BOTTOM = 255;

function label(environment: string) {
  return environmentLabels[environment] ?? environment;
}

function EquityChart({ performance }: { performance: EnvironmentPerformance }) {
  const [inspection, setInspection] = useState<number | null>(null);
  const points = performance.points.filter((point) => point.is_complete && point.drawdown_pct !== null);
  const name = label(performance.environment);
  if (points.length < 2) return <p className="chart-empty">{name} needs two complete daily snapshots before equity can be charted.</p>;
  const selectedIndex = Math.min(inspection ?? points.length - 1, points.length - 1);
  const selected = points[selectedIndex];
  const equities = points.map((point) => Number(point.equity));
  const drawdowns = points.map((point) => Number(point.drawdown_pct));
  const min = Math.min(...equities), max = Math.max(...equities);
  const deepest = Math.max(...drawdowns);
  const x = (index: number) => LEFT + index / (points.length - 1) * (RIGHT - LEFT);
  const equityY = (value: number) => EQUITY_BOTTOM - (value - min) / (max - min || 1) * (EQUITY_BOTTOM - TOP);
  const drawdownY = (value: number) => DRAWDOWN_TOP + value / (deepest || 1) * (DRAWDOWN_BOTTOM - DRAWDOWN_TOP);
  const line = (values: number[], y: (value: number) => number) =>
    values.map((value, index) => `${index ? "L" : "M"} ${x(index).toFixed(1)} ${y(value).toFixed(1)}`).join(" ");
  const readout = `${selected.date}: equity ${selected.equity} ${performance.currency}, drawdown ${selected.drawdown_pct}%`;

  return (
    <div className="backtest-chart">
      <ul className="backtest-legend" aria-label="Chart legend">
        <li><span className="legend-swatch legend-strategy" aria-hidden="true" />Daily equity</li>
        <li><span className="legend-swatch legend-drawdown" aria-hidden="true" />Drawdown from peak</li>
      </ul>
      <div className="chart-readout" aria-live="polite">
        <span>{selected.date} · </span>
        <strong>Equity {selected.equity} {performance.currency}</strong>
        <span> · Drawdown {selected.drawdown_pct}%</span>
      </div>
      <div className="chart-plot">
        <svg viewBox="0 0 900 270" preserveAspectRatio="none" role="img" aria-label={`${name} daily equity and drawdown`}>
          <title>{name} daily equity and drawdown</title>
          <desc>Equity is the upper line and drawdown from the running peak is the lower area. Use the slider to inspect exact values.</desc>
          {[TOP, EQUITY_BOTTOM, DRAWDOWN_TOP].map((gridY) =>
            <line key={gridY} x1={LEFT} x2={RIGHT} y1={gridY} y2={gridY} className="chart-grid" />)}
          <path d={`${line(drawdowns, drawdownY)} L ${RIGHT} ${DRAWDOWN_TOP} L ${LEFT} ${DRAWDOWN_TOP} Z`}
            className="performance-drawdown" data-series="drawdown" />
          <path d={line(equities, equityY)} className="backtest-line-strategy" data-series="equity" vectorEffect="non-scaling-stroke" />
          <line x1={x(selectedIndex)} x2={x(selectedIndex)} y1={TOP} y2={DRAWDOWN_BOTTOM} className="chart-crosshair" />
        </svg>
        <div className="chart-axis" aria-hidden="true">
          <span>{max.toFixed(2)}</span>
          <span>-{deepest.toFixed(2)}%</span>
        </div>
      </div>
      <div className="chart-dates" aria-hidden="true"><span>{points[0].date}</span><span>{points.at(-1)?.date}</span></div>
      <label className="snapshot-control">
        Inspect {name.toLowerCase()} date
        <input type="range" min="0" max={points.length - 1} value={selectedIndex} aria-valuetext={readout}
          onChange={(event) => setInspection(Number(event.target.value))} />
      </label>
    </div>
  );
}

function Environment({ performance }: { performance: EnvironmentPerformance }) {
  const name = label(performance.environment);
  const skipped = performance.points.filter((point) => !point.is_complete).length;
  const { slippage } = performance;
  return (
    <article className="performance-environment" aria-label={`${name} performance`}>
      <div className="card-heading">
        <h3>{name}</h3>
        <span className="muted">
          {performance.accounts.length
            ? performance.accounts.map((account) => account.label).join(" · ")
            : "No accounts connected"}
        </span>
      </div>
      {!performance.accounts.length
        ? <p className="state state-empty">No {name.toLowerCase()} account is connected, so there is no {name.toLowerCase()} performance yet.</p>
        : !performance.points.length
          ? <p className="state state-empty">No daily equity has been recorded for {name.toLowerCase()} yet. It appears after the first refresh.</p>
          : <>
            <EquityChart performance={performance} />
            {skipped > 0 && <p className="chart-caption">{skipped} {skipped === 1 ? "day is" : "days are"} left out because not every account reported a value.</p>}
            <dl className="metric-grid backtest-metrics" aria-label={`${name} performance metrics`}>
              <div><dt>Latest equity</dt><dd>{performance.latest_equity ?? "Not available"}</dd></div>
              <div><dt>Peak equity</dt><dd>{performance.peak_equity ?? "Not available"}</dd></div>
              <div><dt>Current drawdown</dt><dd>{performance.current_drawdown_pct !== null ? `${performance.current_drawdown_pct}%` : "Not available"}</dd></div>
              <div><dt>Max drawdown</dt><dd>{performance.max_drawdown_pct !== null ? `${performance.max_drawdown_pct}%` : "Not available"}</dd></div>
              <div><dt>Slippage</dt><dd>{slippage.average_bps !== null ? `${slippage.average_bps} bps` : "No fills yet"}</dd></div>
              <div><dt>Slippage cost</dt><dd>{slippage.cost !== null ? `${slippage.cost} ${performance.currency}` : "No fills yet"}</dd></div>
              <div><dt>Filled orders measured</dt><dd>{slippage.filled_orders}</dd></div>
            </dl>
          </>}
    </article>
  );
}

export function PerformanceSection() {
  const performanceQuery = useQuery({ queryKey: ["performance"], queryFn: getPerformance });
  const environments = performanceQuery.data?.environments ?? [];

  return (
    <section id="performance" className="content-section performance-section" aria-labelledby="performance-heading">
      <div className="section-heading">
        <div>
          <h2 id="performance-heading">Performance</h2>
          <p className="muted">Daily equity, drawdown and slippage. Paper and live are never combined.</p>
        </div>
      </div>
      {performanceQuery.isPending ? <p className="state" role="status">Loading performance…</p>
        : performanceQuery.isError ? <p className="inline-alert" role="alert">Performance is unavailable.</p>
        : <>
          {environments.map((performance) =>
            <Environment key={`${performance.environment}-${performance.currency}`} performance={performance} />)}
          <p className="chart-caption">Equity is the sum of each account's recorded daily value. Slippage compares each fill with the last quote when the order was drafted; a positive number is a cost.</p>
        </>}
    </section>
  );
}
