import { useState } from "react";

import type { BacktestRunDetail } from "./strategiesApi";

const LEFT = 24, RIGHT = 876, TOP = 35, BOTTOM = 235;

export function BacktestChart({ run, strategyName }: { run: BacktestRunDetail; strategyName: string }) {
  const [inspection, setInspection] = useState<number | null>(null);
  const points = run.equity_curve.filter((point) =>
    Number.isFinite(Number(point.strategy)) && Number.isFinite(Number(point.benchmark))
    && Number.isFinite(Date.parse(point.date)));
  if (points.length < 2) return <p className="chart-empty">This run has no equity curve to chart.</p>;
  const selectedIndex = Math.min(inspection ?? points.length - 1, points.length - 1);
  const selected = points[selectedIndex];
  const values = points.flatMap((point) => [Number(point.strategy), Number(point.benchmark)]);
  const min = Math.min(...values), max = Math.max(...values);
  const span = max - min || 1;
  const times = points.map((point) => Date.parse(point.date));
  const firstTime = times[0], timeSpan = times[times.length - 1] - firstTime;
  const x = (index: number) => LEFT + (timeSpan > 0
    ? (times[index] - firstTime) / timeSpan
    : index / (points.length - 1)) * (RIGHT - LEFT);
  const y = (value: string) => BOTTOM - (Number(value) - min) / span * (BOTTOM - TOP);
  const path = (key: "strategy" | "benchmark") =>
    points.map((point, index) => `${index ? "L" : "M"} ${x(index).toFixed(1)} ${y(point[key]).toFixed(1)}`).join(" ");
  const benchmark = run.benchmark_symbol;

  return (
    <div className="backtest-chart">
      <ul className="backtest-legend" aria-label="Chart legend">
        <li><span className="legend-swatch legend-strategy" aria-hidden="true" />{strategyName}</li>
        <li><span className="legend-swatch legend-benchmark" aria-hidden="true" />{benchmark}</li>
      </ul>
      <div className="chart-readout" aria-live="polite">
        <span>{selected.date} · </span>
        <strong>{strategyName} {selected.strategy}</strong>
        <span> · {benchmark} {selected.benchmark}</span>
      </div>
      <div className="chart-plot">
        <svg viewBox="0 0 900 270" preserveAspectRatio="none" role="img"
          aria-label={`${strategyName} backtest equity against ${benchmark}`}>
          <title>{strategyName} against {benchmark}</title>
          <desc>Both lines start with {run.initial_cash} on {run.start_date}. Use the slider to inspect exact values.</desc>
          {[TOP, (TOP + BOTTOM) / 2, BOTTOM].map((gridY) =>
            <line key={gridY} x1={LEFT} x2={RIGHT} y1={gridY} y2={gridY} className="chart-grid" />)}
          <path d={path("benchmark")} className="backtest-line-benchmark" data-series="benchmark" vectorEffect="non-scaling-stroke" />
          <path d={path("strategy")} className="backtest-line-strategy" data-series="strategy" vectorEffect="non-scaling-stroke" />
          <line x1={x(selectedIndex)} x2={x(selectedIndex)} y1="24" y2="246" className="chart-crosshair" />
          <rect x={LEFT} y="24" width={RIGHT - LEFT} height="222" fill="transparent"
            onMouseMove={(event) => {
              const box = event.currentTarget.getBoundingClientRect();
              if (!box.width) return;
              const ratio = Math.min(Math.max((event.clientX - box.left) / box.width, 0), 1);
              const pointerX = LEFT + ratio * (RIGHT - LEFT);
              setInspection(points.reduce((nearest, _point, index) =>
                Math.abs(x(index) - pointerX) < Math.abs(x(nearest) - pointerX) ? index : nearest, 0));
            }} />
        </svg>
        <div className="chart-axis" aria-hidden="true">
          <span>{max.toFixed(2)}</span>
          <span>{min.toFixed(2)}</span>
        </div>
      </div>
      <div className="chart-dates" aria-hidden="true"><span>{points[0].date}</span><span>{points.at(-1)?.date}</span></div>
      <label className="snapshot-control">
        Inspect backtest date
        <input type="range" min="0" max={points.length - 1} value={selectedIndex}
          aria-valuetext={`${selected.date}: ${strategyName} ${selected.strategy}, ${benchmark} ${selected.benchmark}`}
          onChange={(event) => setInspection(Number(event.target.value))} />
      </label>
      <p className="chart-caption">Equity from {run.initial_cash} starting cash, {run.start_date} to {run.end_date}, as recorded by the run. Backtested results are hypothetical and are not account performance.</p>
    </div>
  );
}
