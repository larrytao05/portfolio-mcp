import { sampleBacktestRuns } from "./sampleBacktestRuns";
import { sampleStrategies } from "./sampleStrategies";

export type MandateLimit = { label: string; value: string };

export type Mandate = {
  objective: string;
  universe: string[];
  benchmark_symbol: string;
  rebalance: string;
  limits: MandateLimit[];
};

export type Strategy = {
  id: string;
  name: string;
  status: "research" | "paper" | "live" | "paused";
  summary: string;
  mandate: Mandate;
};

export type BacktestPoint = { date: string; strategy: string; benchmark: string };

export type BacktestMetrics = {
  total_return_pct: string;
  benchmark_return_pct: string;
  excess_return_pct: string;
  cagr_pct: string;
  volatility_pct: string;
  sharpe_ratio: string;
  max_drawdown_pct: string;
  benchmark_max_drawdown_pct: string;
  trades: number;
};

export type BacktestRun = {
  id: string;
  strategy_id: string;
  status: string;
  start_date: string;
  end_date: string;
  completed_at: string;
  benchmark_symbol: string;
  metrics: BacktestMetrics;
  points: BacktestPoint[];
};

export type StrategiesResponse = { strategies: Strategy[]; is_sample: boolean };
export type BacktestRunsResponse = { runs: BacktestRun[]; is_sample: boolean };

// The strategy, mandate and backtest_runs endpoints do not exist yet. These two
// functions are the only place sample data enters the dashboard: replace their
// bodies with requests to the real endpoints and return is_sample: false.
export async function getStrategies(): Promise<StrategiesResponse> {
  return { strategies: sampleStrategies, is_sample: true };
}

export async function getBacktestRuns(strategyId: string): Promise<BacktestRunsResponse> {
  return {
    runs: sampleBacktestRuns.filter((run) => run.strategy_id === strategyId),
    is_sample: true,
  };
}
