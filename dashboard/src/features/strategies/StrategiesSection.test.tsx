import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StrategiesSection } from "./StrategiesSection";
import type { BacktestMetrics, BacktestRun, RuleMenu, Rules, Strategy, StrategyRevision } from "./strategiesApi";

const api = vi.hoisted(() => ({ getStrategies: vi.fn(), getBacktestRuns: vi.fn(), getBacktestRun: vi.fn(), runBacktest: vi.fn(), reviewRules: vi.fn(), saveStrategy: vi.fn(),
  createMandate: vi.fn(), updateMandate: vi.fn(), getSchedules: vi.fn(), saveSchedule: vi.fn(), getJobRuns: vi.fn(), getJobAlerts: vi.fn(),
}));
const client = vi.hoisted(() => ({ getAccounts: vi.fn() }));
vi.mock("../../api/client", () => client);
vi.mock("./strategiesApi", () => api);
vi.mock("../desk/DeskPreferencesPanel", () => ({ DeskPreferencesPanel: () => null }));

const strategies: Strategy[] = [
  {
    id: "alpha",
    shipped: false,
    authored: false,
    revisions: [],
    strategy_revisions: [],
    description: null,
    params: [],
    backtest_run_count: 2,
    latest_backtest_at: "2026-12-01T14:30:00+00:00",
    mandates: [{
      id: "m1",
      strategy_id: "alpha",
      strategy_revision: 1,
      version: 3,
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
  { id: "beta", shipped: false, authored: false, revisions: [], strategy_revisions: [], description: null, params: [], backtest_run_count: 0, latest_backtest_at: null, mandates: [] },
  {
    id: "moving_average_trend",
    shipped: true,
    authored: false,
    revisions: [],
    strategy_revisions: [],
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

const rule_menu: RuleMenu = {
  version: 1,
  symbols: ["GLD", "QQQ", "SPY", "TLT"],
  max_symbols: 20,
  max_conditions: 6,
  max_days: 250,
  max_description: 2000,
  indicators: [
    { name: "price", label: "Price (adjusted close)", min_days: null, unit: "dollars" },
    { name: "moving_average", label: "Moving average of the price", min_days: 2, unit: "dollars" },
    { name: "momentum", label: "Return over N days", min_days: 1, unit: "percent" },
  ],
  operators: [{ name: "above", label: "is above" }, { name: "below", label: "is below" }, { name: "crosses_below", label: "crosses below" }],
  rank_orders: [{ name: "highest", label: "Highest first" }, { name: "lowest", label: "Lowest first" }],
  weightings: [{ name: "equal_slots", label: "Equal slots" }, { name: "fixed", label: "A fixed percent" }],
  rebalances: [{ name: "on_change", label: "Only on change" }, { name: "monthly", label: "Monthly" }],
};

function savedRules(days: number): Rules {
  return {
    version: 1,
    universe: ["SPY", "TLT"],
    entry: [{ left: { indicator: "price" }, op: "above", right: { indicator: "moving_average", days } }],
    exit: [],
    rank: null,
    weight: { kind: "equal_slots" },
    rebalance: "monthly",
  };
}

function revision(number: number, days: number, description: string): StrategyRevision {
  return {
    revision: number,
    description,
    rules: savedRules(days),
    rules_text: ["Universe: SPY, TLT.", `Hold a symbol only while its price is above its ${days}-day moving average.`],
    created_at: `2026-12-0${number}T14:30:00+00:00`,
  };
}

const authored: Strategy = {
  id: "my-trend",
  shipped: false,
  authored: true,
  revisions: [revision(2, 50, "Slower trend."), revision(1, 20, "Fast trend.")],
  strategy_revisions: [2, 1].map((number) => ({ revision: number, strategy: "rules", params: { rules: "{}" }, created_at: `2026-12-0${number}T14:30:00+00:00` })),
  description: "Slower trend.",
  params: [],
  backtest_run_count: 0,
  latest_backtest_at: null,
  mandates: [],
};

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
    strategy_revision: 1,
    strategy: strategyId,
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
    api.getStrategies.mockResolvedValue({ strategies, backtest_limits, rule_menu });
    api.getSchedules.mockResolvedValue({ schedules: [] });
    api.getJobRuns.mockResolvedValue({ trading_date: null, runs: [] });
    api.getJobAlerts.mockResolvedValue({ trading_date: null, channel: null, alerts: [] });
    client.getAccounts.mockResolvedValue({ accounts: [{ id: "acct-1", label: "Paper account" }, { id: "acct-2", label: "Second paper account" }] });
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

  it("authors a strategy: builds rules from the menu, reviews what the desk read back, then saves", async () => {
    const reviewed = { rules: savedRules(50), rules_text: ["Universe: SPY, TLT.", "Hold while above the 50-day average."] };
    api.reviewRules.mockResolvedValue(reviewed);
    api.saveStrategy.mockImplementation(async () => {
      api.getStrategies.mockResolvedValue({ strategies: [...strategies, { ...authored, revisions: [revision(1, 50, "Hold what trends.")], description: "Hold what trends." }], backtest_limits, rule_menu });
      return { id: "my-trend", ...revision(1, 50, "Hold what trends.") };
    });
    renderSection();
    fireEvent.click(await screen.findByRole("button", { name: "New strategy" }));
    const form = screen.getByRole("form", { name: "Strategy rules" });
    expect(within(form).getByText(/stored and shown, and never run/)).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Rules to review" })).toBeNull();

    fireEvent.change(within(form).getByLabelText(/^Name/), { target: { value: "my-trend" } });
    fireEvent.change(within(form).getByLabelText(/^Description/), { target: { value: "Hold what trends." } });
    fireEvent.click(within(form).getByLabelText("TLT"));
    fireEvent.change(within(form).getByLabelText("Buy condition 1 compared with days"), { target: { value: "50" } });
    fireEvent.click(within(form).getByRole("button", { name: "Add sell condition" }));
    fireEvent.change(within(form).getByLabelText("Sell condition 1 comparison"), { target: { value: "crosses_below" } });
    fireEvent.change(within(form).getByLabelText("Sell condition 1 compared with"), { target: { value: "value" } });
    fireEvent.change(within(form).getByLabelText("Sell condition 1 compared with number"), { target: { value: "90.5" } });
    fireEvent.click(within(form).getByLabelText("Hold only the top symbols by a score"));
    fireEvent.change(within(form).getByLabelText("Weights"), { target: { value: "fixed" } });
    fireEvent.change(within(form).getByLabelText("Percent each"), { target: { value: "40" } });
    fireEvent.submit(form);

    const review = await screen.findByRole("region", { name: "Rules to review" });
    expect(api.reviewRules.mock.calls[0][0]).toEqual({
      version: 1,
      universe: ["SPY", "TLT"],
      entry: [{ left: { indicator: "price" }, op: "above", right: { indicator: "moving_average", days: 50 } }],
      exit: [{ left: { indicator: "price" }, op: "crosses_below", right: { value: "90.5" } }],
      rank: { by: { indicator: "momentum", days: 60 }, order: "highest", top: 1 },
      weight: { kind: "fixed", percent: "40" },
      rebalance: "monthly",
    });
    expect(within(review).getAllByRole("listitem").map((item) => item.textContent)).toEqual(reviewed.rules_text);
    expect(api.saveStrategy).not.toHaveBeenCalled();

    // Changing a rule discards the review: only reviewed rules can be saved.
    fireEvent.change(within(form).getByLabelText("Rebalance"), { target: { value: "on_change" } });
    expect(screen.queryByRole("region", { name: "Rules to review" })).toBeNull();
    fireEvent.submit(form);
    fireEvent.click(await screen.findByRole("button", { name: "Save as revision 1" }));

    expect(await screen.findByRole("region", { name: "Saved rules" })).toBeTruthy();
    expect(api.saveStrategy.mock.calls[0][0]).toEqual({ id: "my-trend", description: "Hold what trends.", rules: reviewed.rules, revision: 1 });
    expect(screen.getByRole("article", { name: "my-trend details" })).toBeTruthy();
    expect(screen.getByText("Hold what trends.")).toBeTruthy();
  });

  it("shows why rules or a save were refused and saves nothing", async () => {
    api.reviewRules.mockRejectedValueOnce(new Error("Choose 1 to 20 symbols"));
    api.reviewRules.mockResolvedValue({ rules: savedRules(200), rules_text: ["Universe: SPY."] });
    api.saveStrategy.mockRejectedValue(new Error("That name belongs to a built-in strategy"));
    renderSection();
    fireEvent.click(await screen.findByRole("button", { name: "New strategy" }));
    const form = screen.getByRole("form", { name: "Strategy rules" });
    fireEvent.change(within(form).getByLabelText(/^Name/), { target: { value: "buy_and_hold" } });
    fireEvent.change(within(form).getByLabelText(/^Description/), { target: { value: "Words." } });
    fireEvent.submit(form);
    expect((await screen.findByRole("alert")).textContent).toBe("Rules not accepted: Choose 1 to 20 symbols");
    expect(screen.queryByRole("button", { name: /Save as revision/ })).toBeNull();
    fireEvent.submit(form);
    fireEvent.click(await screen.findByRole("button", { name: "Save as revision 1" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Not saved: That name belongs to a built-in strategy");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("list", { name: "Strategy list" })).toBeTruthy();
  });

  it("shows an authored strategy's saved revisions and backtests the one picked", async () => {
    api.getStrategies.mockResolvedValue({ strategies: [...strategies, authored], backtest_limits, rule_menu });
    const recorded = { ...run(9, "2023-01-03", "7.25", "my-trend"), trial_number: 1, strategy: "rules" };
    api.runBacktest.mockImplementation(async () => {
      api.getBacktestRuns.mockResolvedValue({ runs: [recorded] });
      return { run: recorded };
    });
    renderSection();
    fireEvent.click(await screen.findByRole("button", { name: /my-trend/ }));
    const rules = screen.getByRole("region", { name: "Saved rules" });
    expect(within(rules).getByRole("heading").textContent).toBe("Rules · revision 2");
    expect(within(rules).getByText(/50-day moving average/)).toBeTruthy();
    expect(screen.getByText("Slower trend.")).toBeTruthy();

    fireEvent.change(within(rules).getByLabelText("Revision"), { target: { value: "1" } });
    expect(within(rules).getByText(/20-day moving average/)).toBeTruthy();
    expect(screen.getByText("Fast trend.")).toBeTruthy();
    const form = screen.getByRole("form", { name: "Run backtest" });
    expect(within(form).getByText(/runs the saved rules of revision 1/)).toBeTruthy();
    fireEvent.submit(form);
    expect(await within(form).findByText("Recorded trial #1.")).toBeTruthy();
    expect(api.runBacktest.mock.calls[0][0]).toMatchObject({ strategy: "my-trend", params: {}, revision: 1 });
    expect(await within(screen.getByLabelText("Backtest metrics")).findByText("Saved rules, revision 1")).toBeTruthy();

    fireEvent.click(within(rules).getByRole("button", { name: "Edit as new revision" }));
    const edit = screen.getByRole("form", { name: "Strategy rules" });
    expect((within(edit).getByLabelText(/^Name/) as HTMLInputElement).disabled).toBe(true);
    expect((within(edit).getByLabelText("Buy condition 1 compared with days") as HTMLInputElement).value).toBe("20");
    expect(within(edit).getByText(/Saving stores them as revision 3.*starts from revision 1/)).toBeTruthy();
  });

  it("says so when no strategy exists", async () => {
    api.getStrategies.mockResolvedValue({ strategies: [], backtest_limits, rule_menu });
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
  it("saves a mandate awaiting approval and approves it as a separate action", async () => {
    api.getStrategies.mockResolvedValue({ strategies: [authored], backtest_limits, rule_menu });
    api.createMandate.mockResolvedValue({ mandate: {} });
    renderSection();
    fireEvent.click(await screen.findByRole("button", { name: "New mandate" }));
    const form = screen.getByRole("form", { name: "New mandate" });
    await within(form).findByRole("option", { name: "Second paper account" });
    fireEvent.change(within(form).getByLabelText("Account"), { target: { value: "acct-2" } });
    fireEvent.change(within(form).getByLabelText("Strategy revision"), { target: { value: "1" } });
    fireEvent.change(within(form).getByLabelText(/Allowed symbols/), { target: { value: "spy, tlt" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save mandate" }));
    await waitFor(() => expect(api.createMandate).toHaveBeenCalledWith({
      strategy_id: "my-trend",
      account_id: "acct-2",
      strategy_revision: 1,
      allowed_symbols: ["SPY", "TLT"],
      max_position_weight: "0.25",
      max_daily_notional_usd: "5000",
      max_daily_orders: 5,
      max_daily_loss_pct: "3",
      max_drawdown_pct: "10",
      market_hours_only: true,
      enabled: false,
    }));
    expect(api.updateMandate).not.toHaveBeenCalled();
  });

  it("approves and revokes a mandate without changing its terms or revision", async () => {
    const [alpha] = strategies;
    const waiting = { ...alpha, mandates: [{ ...alpha.mandates[0], enabled: false }] };
    api.getStrategies.mockResolvedValue({ strategies: [waiting], backtest_limits, rule_menu });
    api.updateMandate.mockResolvedValue({ mandate: {} });
    renderSection();
    const mandate = await screen.findByRole("region", { name: "Mandate for Paper account" });
    expect(within(mandate).getByText("Awaiting approval")).toBeTruthy();
    expect(within(mandate).getByText("Revision 1")).toBeTruthy();
    fireEvent.click(within(mandate).getByRole("button", { name: "Approve mandate" }));
    await waitFor(() => expect(api.updateMandate).toHaveBeenCalledWith("m1", {
      version: 3,
      allowed_symbols: ["SPY", "TLT"],
      max_position_weight: "0.6",
      max_daily_notional_usd: "5000",
      max_daily_orders: 5,
      max_daily_loss_pct: "3",
      max_drawdown_pct: "10",
      market_hours_only: true,
      enabled: true,
    }));
    expect(api.saveSchedule).not.toHaveBeenCalled();
  });

  it("returns an edited mandate to awaiting approval and shows a refused save", async () => {
    const [alpha] = strategies;
    const revisions = [2, 1].map((number) => ({ revision: number, strategy: "trend", params: {}, created_at: "2026-12-01T14:30:00+00:00" }));
    api.getStrategies.mockResolvedValue({ strategies: [{ ...alpha, strategy_revisions: revisions }], backtest_limits, rule_menu });
    api.updateMandate.mockRejectedValue(new Error("The mandate was changed by someone else"));
    renderSection();
    const mandate = await screen.findByRole("region", { name: "Mandate for Paper account" });
    expect(within(mandate).getByText("Approved")).toBeTruthy();
    fireEvent.click(within(mandate).getByRole("button", { name: "Edit terms" }));
    const form = within(mandate).getByRole("form", { name: "Edit mandate terms" });
    fireEvent.change(within(form).getByLabelText("Max daily orders"), { target: { value: "2" } });
    expect((within(form).getByLabelText("Strategy revision") as HTMLSelectElement).value).toBe("1");
    fireEvent.click(within(form).getByRole("button", { name: "Save mandate" }));
    await waitFor(() => expect(api.updateMandate).toHaveBeenCalledWith("m1", expect.objectContaining({ version: 3, max_daily_orders: 2, enabled: false, strategy_revision: 1 })));
    expect((await within(form).findByRole("alert")).textContent).toContain("Mandate not saved: The mandate was changed by someone else");
  });

  it("saves an edit against the version the owner opened, not a later one", async () => {
    const [alpha] = strategies;
    api.updateMandate.mockResolvedValue({ mandate: {} });
    api.createMandate.mockResolvedValue({ mandate: {} });
    renderSection();
    const mandate = await screen.findByRole("region", { name: "Mandate for Paper account" });
    fireEvent.click(within(mandate).getByRole("button", { name: "Edit terms" }));
    // Someone else's edit arrives with the next refetch, here after a second mandate is saved.
    api.getStrategies.mockResolvedValue({
      strategies: [{ ...alpha, mandates: [{ ...alpha.mandates[0], version: 4, max_daily_orders: 9 }] }], backtest_limits, rule_menu,
    });
    api.getStrategies.mockClear();
    window.dispatchEvent(new Event("visibilitychange"));
    await waitFor(() => expect(api.getStrategies).toHaveBeenCalled());
    await within(mandate).findByText("Mandate · Paper account");
    await waitFor(() => expect(api.getStrategies.mock.results[0]).toBeTruthy());
    await new Promise((resolve) => setTimeout(resolve, 20));
    fireEvent.click(within(mandate).getByRole("button", { name: "Save mandate" }));
    await waitFor(() => expect(api.updateMandate).toHaveBeenCalledWith("m1", expect.objectContaining({ version: 3 })));
  });

  it("saves a schedule paused on the picked revision and activates it as a separate action", async () => {
    api.getStrategies.mockResolvedValue({ strategies: [authored], backtest_limits, rule_menu });
    api.saveSchedule.mockResolvedValue({ schedule: {} });
    renderSection();
    const schedule = await screen.findByRole("region", { name: "Schedule" });
    expect(await within(schedule).findByText("No schedule has been saved for this strategy yet.")).toBeTruthy();
    expect(within(schedule).queryByRole("button", { name: "Activate schedule" })).toBeNull();
    fireEvent.change(within(schedule).getByLabelText("Strategy revision"), { target: { value: "1" } });
    fireEvent.change(within(schedule).getByLabelText("Run at (New York time)"), { target: { value: "10:15" } });
    fireEvent.click(within(schedule).getByRole("button", { name: "Save schedule" }));
    await waitFor(() => expect(api.saveSchedule).toHaveBeenCalledWith("my-trend", { strategy_revision: 1, run_at: "10:15", active: false }));

    api.getSchedules.mockResolvedValue({ schedules: [{ strategy_id: "my-trend", strategy_revision: 1, strategy: "rules", params: {}, run_at: "10:15", active: false }] });
    cleanup();
    renderSection();
    const saved = await screen.findByRole("region", { name: "Schedule" });
    expect(await within(saved).findByText("Paused")).toBeTruthy();
    expect(within(saved).getByText("No approved mandate covers revision 1, so this schedule places no orders.")).toBeTruthy();
    fireEvent.click(within(saved).getByRole("button", { name: "Activate schedule" }));
    await waitFor(() => expect(api.saveSchedule).toHaveBeenLastCalledWith("my-trend", { strategy_revision: 1, run_at: "10:15", active: true }));
    expect(api.updateMandate).not.toHaveBeenCalled();
    expect(api.createMandate).not.toHaveBeenCalled();
  });

  it("keeps an unpinned mandate unpinned when its terms are edited", async () => {
    const [alpha] = strategies;
    const revisions = [{ revision: 1, strategy: "trend", params: {}, created_at: "2026-12-01T14:30:00+00:00" }];
    const unpinned = { ...alpha, strategy_revisions: revisions, mandates: [{ ...alpha.mandates[0], strategy_revision: null }] };
    api.getStrategies.mockResolvedValue({ strategies: [unpinned], backtest_limits, rule_menu });
    api.updateMandate.mockResolvedValue({ mandate: {} });
    renderSection();
    const mandate = await screen.findByRole("region", { name: "Mandate for Paper account" });
    expect(within(mandate).getByText("Not pinned")).toBeTruthy();
    fireEvent.click(within(mandate).getByRole("button", { name: "Edit terms" }));
    fireEvent.click(within(mandate).getByRole("button", { name: "Save mandate" }));
    await waitFor(() => expect(api.updateMandate).toHaveBeenCalled());
    expect(api.updateMandate.mock.calls[0][1]).not.toHaveProperty("strategy_revision");
  });

  it("asks for a saved revision before a strategy can be scheduled", async () => {
    renderSection();
    const schedule = await screen.findByRole("region", { name: "Schedule" });
    expect(await within(schedule).findByText("A schedule is pinned to a saved revision. Run a backtest first to record one.")).toBeTruthy();
    expect(within(schedule).queryByRole("button", { name: "Save schedule" })).toBeNull();
  });

  it("shows recent job runs and alerts, and says when either is unavailable", async () => {
    api.getJobRuns.mockResolvedValue({
      trading_date: "2026-09-11",
      runs: [{ trading_date: "2026-09-11", job: "strategy", key: "alpha", scheduled_for: "2026-09-11T13:45:00+00:00", started_at: "2026-09-11T13:45:02+00:00", finished_at: "2026-09-11T13:45:03+00:00", status: "blocked", detail: { code: "kill_switch" } }],
    });
    api.getJobAlerts.mockResolvedValue({
      trading_date: "2026-09-11",
      channel: null,
      alerts: [{ trading_date: "2026-09-11", job: "strategy", key: "alpha", code: "kill_switch", kind: "blocked", title: "Strategy alpha was blocked", body: "The kill switch is on.", created_at: "2026-09-11T13:45:03+00:00", sent_at: null, last_error: null }],
    });
    renderSection();
    const activity = await screen.findByRole("region", { name: "Desk activity" });
    const run = within(await within(activity).findByRole("table", { name: "Job runs" })).getAllByRole("row")[1];
    expect(run.textContent).toBe("09:45 AMstrategy · alphablockedkill_switch");
    const alert = within(within(activity).getByRole("table", { name: "Alerts" })).getAllByRole("row")[1];
    expect(alert.textContent).toContain("Strategy alpha was blockedThe kill switch is on.Not sent");
    expect(within(activity).getByText("Trading day 2026-09-11 · New York time")).toBeTruthy();

    api.getJobRuns.mockRejectedValue(new Error("down"));
    cleanup();
    renderSection();
    expect(await screen.findByText("Job runs are unavailable.")).toBeTruthy();
  });
});
