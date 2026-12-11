import { getJson } from "../../api/client";

export type Mandate = {
  id: string;
  strategy_id: string;
  account_id: string;
  account_label: string | null;
  environment: string;
  allowed_symbols: string[];
  max_position_weight: string;
  max_daily_notional_usd: string;
  max_daily_orders: number;
  max_daily_loss_pct: string;
  max_drawdown_pct: string;
  market_hours_only: boolean;
  enabled: boolean;
};

export type StrategyParam = {
  name: string;
  label: string;
  kind: "symbol" | "symbols" | "integer";
  default: string;
  help: string;
  minimum: number | null;
  maximum: number | null;
};

export type BacktestLimits = {
  holdout_start: string;
  min_initial_cash: string;
  max_initial_cash: string;
  max_cost_bps: string;
};

export type RunBacktestInput = {
  strategy: string;
  params: Record<string, string>;
  revision?: number;
  start_date: string;
  end_date: string;
  initial_cash: string;
  fee_bps: string;
  slippage_bps: string;
};

export type Measure = { indicator: string; days?: number } | { value: string };
export type Condition = { left: Measure; op: string; right: Measure };
export type Rules = {
  version: number;
  universe: string[];
  entry: Condition[];
  exit: Condition[];
  rank: { by: Measure; order: string; top: number } | null;
  weight: { kind: string; percent?: string };
  rebalance: string;
};
export type ReviewedRules = { rules: Rules; rules_text: string[] };
export type StrategyRevision = ReviewedRules & { revision: number; description: string; created_at: string };

type Choice = { name: string; label: string };
export type RuleMenu = {
  version: number;
  symbols: string[];
  max_symbols: number;
  max_conditions: number;
  max_days: number;
  max_description: number;
  indicators: (Choice & { min_days: number | null; unit: "dollars" | "percent" })[];
  operators: Choice[];
  rank_orders: Choice[];
  weightings: Choice[];
  rebalances: Choice[];
};

export type Strategy = {
  id: string;
  shipped: boolean;
  authored: boolean;
  revisions: StrategyRevision[];
  description: string | null;
  params: StrategyParam[];
  mandates: Mandate[];
  backtest_run_count: number;
  latest_backtest_at: string | null;
};

export type BacktestMetrics = {
  final_equity: string;
  total_return_pct: string;
  annual_return_pct: string;
  max_drawdown_pct: string;
  sharpe: string | null;
  turnover: string;
};

export type BacktestRun = {
  id: number;
  strategy_id: string;
  strategy_revision: number;
  strategy: string;
  params: Record<string, unknown>;
  trial_number: number;
  holdout: boolean;
  start_date: string;
  end_date: string;
  sessions: number;
  initial_cash: string;
  fee_bps: string;
  slippage_bps: string;
  trade_count: number;
  metrics: BacktestMetrics;
  benchmark_symbol: string;
  benchmark: BacktestMetrics;
  excess_return_pct: string;
  created_at: string;
};

export type BacktestPoint = { date: string; strategy: string; benchmark: string };
export type BacktestRunDetail = BacktestRun & { equity_curve: BacktestPoint[] };

export function getStrategies(): Promise<{ strategies: Strategy[]; backtest_limits: BacktestLimits; rule_menu: RuleMenu }> {
  return getJson("/api/strategies");
}

export function getBacktestRuns(strategyId: string): Promise<{ runs: BacktestRun[] }> {
  return getJson(`/api/backtest-runs?strategy=${encodeURIComponent(strategyId)}`);
}

export function getBacktestRun(runId: number): Promise<{ run: BacktestRunDetail }> {
  return getJson(`/api/backtest-runs/${runId}`);
}

export function runBacktest(input: RunBacktestInput): Promise<{ run: BacktestRun }> {
  return getJson("/api/backtest-runs", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(input),
  });
}

function postJson<T>(path: string, body: unknown): Promise<T> {
  return getJson(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function reviewRules(rules: unknown): Promise<ReviewedRules> {
  return postJson("/api/strategy-rules/review", { rules });
}

export function saveStrategy(input: { id: string; description: string; rules: Rules; revision: number }): Promise<StrategyRevision & { id: string }> {
  return postJson("/api/strategies", input);
}
