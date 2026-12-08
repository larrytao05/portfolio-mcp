import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StrategiesSection } from "./StrategiesSection";
import type { BacktestRun, Strategy } from "./strategiesApi";

const api = vi.hoisted(() => ({ getStrategies: vi.fn(), getBacktestRuns: vi.fn() }));
vi.mock("./strategiesApi", () => api);

const strategies: Strategy[] = [
  {
    id: "alpha",
    name: "Alpha",
    status: "paper",
    summary: "Alpha summary.",
    mandate: {
      objective: "Alpha objective.",
      universe: ["SPY", "TLT"],
      benchmark_symbol: "SPY",
      rebalance: "Monthly",
      limits: [{ label: "Max position weight", value: "60%" }],
    },
  },
  {
    id: "beta",
    name: "Beta",
    status: "research",
    summary: "Beta summary.",
    mandate: { objective: "Beta objective.", universe: ["GLD"], benchmark_symbol: "SPY", rebalance: "Weekly", limits: [] },
  },
];

function run(id: string, start: string, totalReturn: string): BacktestRun {
  return {
    id,
    strategy_id: "alpha",
    status: "completed",
    start_date: start,
    end_date: "2024-12-31",
    completed_at: "2026-12-01T14:30:00Z",
    benchmark_symbol: "SPY",
    metrics: {
      total_return_pct: totalReturn,
      benchmark_return_pct: "58.240",
      excess_return_pct: "-29.26",
      cagr_pct: "13.66",
      volatility_pct: "10.60",
      sharpe_ratio: "1.26",
      max_drawdown_pct: "-12.57",
      benchmark_max_drawdown_pct: "-9.97",
      trades: 48,
    },
    points: [
      { date: start, strategy: "100.00", benchmark: "100.00" },
      { date: "2024-06-28", strategy: "110.50", benchmark: "120.25" },
      { date: "2024-12-31", strategy: "128.98", benchmark: "158.24" },
    ],
  };
}

function renderSection() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><StrategiesSection /></QueryClientProvider>);
}

describe("StrategiesSection", () => {
  beforeEach(() => {
    api.getStrategies.mockResolvedValue({ strategies, is_sample: true });
    api.getBacktestRuns.mockImplementation(async (id: string) => ({
      runs: id === "alpha" ? [run("r1", "2023-01-03", "28.98"), run("r2", "2024-01-02", "11.57")] : [],
      is_sample: true,
    }));
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("lists strategies with mandates and shows the first strategy's backtest against its benchmark", async () => {
    const { container } = renderSection();
    const list = await screen.findByRole("list", { name: "Strategy list" });
    expect(within(list).getAllByRole("button").map((button) => button.getAttribute("aria-pressed"))).toEqual(["true", "false"]);
    expect(screen.getByRole("note").textContent).toContain("Sample data");

    const mandate = screen.getByRole("region", { name: "Mandate" });
    expect(within(mandate).getByText("Alpha objective.")).toBeTruthy();
    expect(within(mandate).getByText("SPY, TLT")).toBeTruthy();
    expect(within(mandate).getByText("60%")).toBeTruthy();

    expect(await screen.findByRole("img", { name: "Alpha backtest against SPY, growth of 100" })).toBeTruthy();
    expect(container.querySelectorAll("path[data-series]")).toHaveLength(2);
    expect(container.querySelector('path[data-series="strategy"]')?.getAttribute("d")).toContain("L 658.3 ");
    const metrics = screen.getByLabelText("Backtest metrics");
    expect(within(metrics).getByText("28.98%")).toBeTruthy();
    expect(within(metrics).getByText("58.240%")).toBeTruthy();
    expect(within(metrics).getByText("-29.26%").className).toContain("negative-value");
    expect(within(metrics).getByText("1.26")).toBeTruthy();
  });

  it("inspects chart dates and switches between runs", async () => {
    renderSection();
    const slider = await screen.findByLabelText("Inspect backtest date");
    expect(slider.getAttribute("aria-valuetext")).toBe("2024-12-31: Alpha 128.98, SPY 158.24");
    fireEvent.change(slider, { target: { value: "1" } });
    expect(slider.getAttribute("aria-valuetext")).toBe("2024-06-28: Alpha 110.50, SPY 120.25");

    fireEvent.change(screen.getByLabelText("Backtest run"), { target: { value: "r2" } });
    expect(within(screen.getByLabelText("Backtest metrics")).getByText("11.57%")).toBeTruthy();
    expect(screen.getByText(/Growth of 100 from 2024-01-02 to 2024-12-31/)).toBeTruthy();
  });

  it("shows an explicit empty state for a strategy without a backtest", async () => {
    renderSection();
    fireEvent.click(await screen.findByRole("button", { name: /Beta/ }));
    expect(await screen.findByText("No backtest has been run for this strategy yet.")).toBeTruthy();
    expect(screen.getByText("Beta objective.")).toBeTruthy();
    expect(screen.queryByLabelText("Backtest metrics")).toBeNull();
    expect(screen.queryByLabelText("Backtest run")).toBeNull();
  });

  it("reports failed loads instead of showing partial data", async () => {
    api.getBacktestRuns.mockRejectedValue(new Error("down"));
    renderSection();
    expect((await screen.findByRole("alert")).textContent).toBe("Backtest runs are unavailable.");
    cleanup();
    api.getStrategies.mockRejectedValue(new Error("down"));
    renderSection();
    expect((await screen.findByRole("alert")).textContent).toBe("Strategies are unavailable.");
    expect(screen.queryByRole("list", { name: "Strategy list" })).toBeNull();
  });
});
