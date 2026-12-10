import { getJson } from "../../api/client";

export type PerformancePoint = {
  date: string;
  equity: string;
  drawdown_pct: string | null;
  is_complete: boolean;
};

export type EnvironmentPerformance = {
  environment: string;
  currency: string;
  accounts: { id: string; label: string }[];
  points: PerformancePoint[];
  latest_equity: string | null;
  peak_equity: string | null;
  current_drawdown_pct: string | null;
  max_drawdown_pct: string | null;
  slippage: { filled_orders: number; cost: string | null; average_bps: string | null };
};

export function getPerformance(): Promise<{ environments: EnvironmentPerformance[] }> {
  return getJson("/api/performance");
}
