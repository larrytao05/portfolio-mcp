import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StrategiesSection } from "./StrategiesSection";
import type { BacktestMetrics, BacktestRun, Strategy } from "./strategiesApi";

const api = vi.hoisted(() => ({ getStrategies: vi.fn(), getBacktestRuns: vi.fn(), getBacktestRun: vi.fn(), runBacktest: vi.fn() }));
vi.mock("./strategiesApi", () => api);

const strategies: Strategy[] = [
  {
    id: "alpha",
    shipped: false,
    description: null,
    params: [],
    backtest_run_count: 2,
    latest_backtest_at: "2026-12-01T14:30:00+00:00",
    mandates: [{
      id: "m1",
      strategy_id: "alpha",
      account_id: "acct-1",
      account_label: "Paper account",
      environment: "paper",
      allowed_symbols: ["SPY", "TLT"],
      max_position_weight: "0.6",
      max_daily_notional_usd: "5000",
      max_daily_orders: 5,
      max_daily_loss_pct: "3",
      max_drawdown_pct: "10",
      market_hours_only: true,
      enabled: true,
    }],
  },
  { id: "beta", shipped: false, description: null, params: [], backtest_run_count: 0, latest_backtest_at: null, mandates: [] },
  {
    id: "moving_average_trend",
    shipped: true,
    description: "Holds each symbol while it closes above its moving average.",
    params: [
      { name: "symbols_csv", label: "Symbols", kind: "symbols", default: "SPY,TLT", help: "1 to 10 symbols.", minimum: 1, maximum: 10 },
      { name: "lookback_days", label: "Moving average days", kind: "integer", default: "200", help: "Sessions in the average.", minimum: 20, maximum: 250 },
    ],
    backtest_run_count: 0,
    latest_backtest_at: null,
    mandates: [],
  },
];
const backtest_limits = { holdout_start: "2025-01-01", min_initial_cash: "1000", max_initial_cash: "100000000", max_cost_bps: "100" };

function metrics(totalReturn: string): BacktestMetrics {
  return {
    final_equity: "128980.00",
    total_return_pct: totalReturn,
    annual_return_pct: "13.66",
    max_drawdown_pct: "12.57",
    sharpe: "1.26",
    turnover: "0.40",
  };
}

function run(id: number, start: string, totalReturn: string, strategyId = "alpha"): BacktestRun {
  return {
    id,
    strategy_id: strategyId,
    params: {},
    trial_number: id,
    holdout: false,
    start_date: start,
    end_date: "2024-12-31",
    sessions: 502,
    initial_cash: "100000.00",
    fee_bps: "1",
    slippage_bps: "5",
    trade_count: 48,
    metrics: metrics(totalReturn),
    benchmark_symbol: "SPY",
    benchmark: { ...metrics("58.24"), max_drawdown_pct: "9.97" },
    excess_return_pct: "-29.26",
    created_at: "2026-12-01T14:30:00+00:00",
  };
}

const runs = [run(2, "2024-01-02", "11.57"), run(1, "2023-01-03", "28.98")];

function renderSection() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><StrategiesSection /></QueryClientProvider>);
}

describe("StrategiesSection", () => {
  beforeEach(() => {
    api.getStrategies.mockResolvedValue({ strategies, backtest_limits });
    api.getBacktestRuns.mockImplementation(async (id: string) => ({ runs: id === "alpha" ? runs : [] }));
    api.getBacktestRun.mockImplementation(async (id: number) => {
      const summary = runs.find((candidate) => candidate.id === id) ?? run(id, "2023-01-03", "9.50", "moving_average_trend");
      return {
        run: {
          ...summary,
          equity_curve: [
            { date: summary.start_date, strategy: "100000.00", benchmark: "100000.00" },
            { date: "2024-06-28", strategy: "110500.00", benchmark: "120250.00" },
            { date: "2024-12-31", strategy: "128980.00", benchmark: "158240.00" },
          ],
        },
      };
    });
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("lists real strategies with their mandates and charts the latest run against its benchmark", async () => {
    const { container } = renderSection();
    const list = await screen.findByRole("list", { name: "Strategy list" });
    expect(within(list).getAllByRole("button").map((button) => button.getAttribute("aria-pressed"))).toEqual(["true", "false", "false"]);
    expect(within(list).getByText("1 mandate · 2 backtest runs")).toBeTruthy();
    expect(within(list).getAllByText("Backtest only")).toHaveLength(2);
    expect(screen.queryByText(/Sample data/)).toBeNull();

    const mandate = screen.getByRole("region", { name: "Mandate for Paper account" });
    expect(within(mandate).getByText("SPY, TLT")).toBeTruthy();
    expect(within(mandate).getByText("$5000")).toBeTruthy();
    expect(within(mandate).getByText("Market hours only")).toBeTruthy();

    expect(await screen.findByRole("img", { name: "alpha backtest equity against SPY" })).toBeTruthy();
    expect(container.querySelectorAll("path[data-series]")).toHaveLength(2);
    const shown = screen.getByLabelText("Backtest metrics");
    expect(within(shown).getByText("11.57%")).toBeTruthy();
    expect(within(shown).getByText("58.24%")).toBeTruthy();
    expect(within(shown).getByText("-29.26%").className).toContain("negative-value");
    expect(within(shown).getByText("1.26")).toBeTruthy();
    expect(within(shown).getByText("1 bps fee · 5 bps slippage")).toBeTruthy();
  });

  it("inspects chart dates and switches between runs", async () => {
    renderSection();
    const slider = await screen.findByLabelText("Inspect backtest date");
    expect(slider.getAttribute("aria-valuetext")).toBe("2024-12-31: alpha 128980.00, SPY 158240.00");
    fireEvent.change(slider, { target: { value: "1" } });
    expect(slider.getAttribute("aria-valuetext")).toBe("2024-06-28: alpha 110500.00, SPY 120250.00");

    fireEvent.change(screen.getByLabelText("Backtest run"), { target: { value: "1" } });
    expect(within(screen.getByLabelText("Backtest metrics")).getByText("28.98%")).toBeTruthy();
    expect(await screen.findByText(/2023-01-03 to 2024-12-31, as recorded by the run/)).toBeTruthy();
  });

  it("shows explicit empty states for a strategy without a mandate or backtest", async () => {
    renderSection();
    fireEvent.click(await screen.findByRole("button", { name: /beta/ }));
    expect(await screen.findByText("No backtest has been run for this strategy yet.")).toBeTruthy();
    expect(screen.getByText("No mandate has been created for this strategy yet.")).toBeTruthy();
    expect(screen.queryByLabelText("Backtest metrics")).toBeNull();
    expect(screen.queryByLabelText("Backtest run")).toBeNull();
  });

  it("runs a backtest for a shipped strategy and charts the recorded run", async () => {
    const recorded = { ...run(7, "2023-01-03", "9.50", "moving_average_trend"), trial_number: 1 };
    api.runBacktest.mockImplementation(async () => {
      api.getBacktestRuns.mockResolvedValue({ runs: [recorded] });
      return { run: recorded };
    });
    renderSection();
    expect(screen.queryByRole("form", { name: "Run backtest" })).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: /moving_average_trend/ }));
    expect(screen.getByText("Holds each symbol while it closes above its moving average.")).toBeTruthy();
    expect(await screen.findByText("No backtest has been run for this strategy yet.")).toBeTruthy();

    const form = screen.getByRole("form", { name: "Run backtest" });
    expect(within(form).getByText(/last allowed end date is 2024-12-31/)).toBeTruthy();
    const days = within(form).getByLabelText(/Moving average days/) as HTMLInputElement;
    expect([days.value, days.min, days.max]).toEqual(["200", "20", "250"]);
    const end = within(form).getByLabelText("End date") as HTMLInputElement;
    expect([end.value, end.max]).toEqual(["2024-12-31", "2024-12-31"]);
    fireEvent.change(days, { target: { value: "50" } });
    fireEvent.change(within(form).getByLabelText("Start date"), { target: { value: "2023-01-01" } });
    fireEvent.submit(form);

    expect(await within(form).findByText("Recorded trial #1.")).toBeTruthy();
    expect(api.runBacktest.mock.calls[0][0]).toEqual({
      strategy: "moving_average_trend",
      params: { symbols_csv: "SPY,TLT", lookback_days: "50" },
      start_date: "2023-01-01",
      end_date: "2024-12-31",
      initial_cash: "100000",
      fee_bps: "1",
      slippage_bps: "5",
    });
    expect(await screen.findByRole("img", { name: "moving_average_trend backtest equity against SPY" })).toBeTruthy();
    expect(within(screen.getByLabelText("Backtest metrics")).getByText("9.50%")).toBeTruthy();
  });

  it("shows why a backtest was rejected and records nothing", async () => {
    api.runBacktest.mockRejectedValue(new Error("Sessions from 2025-01-01 are held out"));
    renderSection();
    fireEvent.click(await screen.findByRole("button", { name: /moving_average_trend/ }));
    const form = await screen.findByRole("form", { name: "Run backtest" });
    fireEvent.submit(form);
    expect((await within(form).findByRole("alert")).textContent).toBe("Backtest not run: Sessions from 2025-01-01 are held out");
    await waitFor(() => expect((within(form).getByRole("button") as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByText("No backtest has been run for this strategy yet.")).toBeTruthy();
  });

  it("says so when no strategy exists", async () => {
    api.getStrategies.mockResolvedValue({ strategies: [], backtest_limits });
    renderSection();
    expect(await screen.findByText(/No strategies yet/)).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Strategy list" })).toBeNull();
  });

  it("reports failed loads instead of showing partial data", async () => {
    api.getBacktestRun.mockRejectedValue(new Error("down"));
    renderSection();
    expect((await screen.findByRole("alert")).textContent).toBe("This run's equity curve is unavailable.");
    expect(within(screen.getByLabelText("Backtest metrics")).getByText("11.57%")).toBeTruthy();
    cleanup();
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
