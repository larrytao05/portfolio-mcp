import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PerformanceSection } from "./PerformanceSection";
import type { EnvironmentPerformance } from "./performanceApi";

const api = vi.hoisted(() => ({ getPerformance: vi.fn() }));
vi.mock("./performanceApi", () => api);

const noSlippage = { filled_orders: 0, cost: null, average_bps: null };
const paper: EnvironmentPerformance = {
  environment: "paper",
  currency: "USD",
  accounts: [{ id: "p1", label: "Alpaca paper" }],
  points: [
    { date: "2026-09-01", equity: "1000.00", drawdown_pct: "0.00", is_complete: true },
    { date: "2026-09-02", equity: "900.00", drawdown_pct: "10.00", is_complete: true },
    { date: "2026-09-03", equity: "400.00", drawdown_pct: null, is_complete: false },
    { date: "2026-09-04", equity: "1100.00", drawdown_pct: "0.00", is_complete: true },
  ],
  latest_equity: "1100.00",
  peak_equity: "1100.00",
  current_drawdown_pct: "0.00",
  max_drawdown_pct: "10.00",
  slippage: { filled_orders: 2, cost: "1.50", average_bps: "4.2" },
};
const live: EnvironmentPerformance = {
  environment: "live", currency: "USD", accounts: [], points: [], latest_equity: null, peak_equity: null,
  current_drawdown_pct: null, max_drawdown_pct: null, slippage: noSlippage,
};

function renderSection() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><PerformanceSection /></QueryClientProvider>);
}

describe("PerformanceSection", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("shows paper equity, drawdown and slippage apart from an empty live environment", async () => {
    api.getPerformance.mockResolvedValue({ environments: [paper, live] });
    renderSection();
    const paperCard = await screen.findByRole("article", { name: "Paper performance" });
    expect(within(paperCard).getByRole("img", { name: "Paper daily equity and drawdown" })).toBeTruthy();
    const shown = within(paperCard).getByLabelText("Paper performance metrics");
    expect(within(shown).getByText("10.00%")).toBeTruthy();
    expect(within(shown).getByText("4.2 bps")).toBeTruthy();
    expect(within(shown).getByText("1.50 USD")).toBeTruthy();
    expect(within(paperCard).getByText(/1 day is left out/)).toBeTruthy();

    const slider = within(paperCard).getByLabelText("Inspect paper date");
    expect(slider.getAttribute("aria-valuetext")).toBe("2026-09-04: equity 1100.00 USD, drawdown 0.00%");
    fireEvent.change(slider, { target: { value: "1" } });
    expect(slider.getAttribute("aria-valuetext")).toBe("2026-09-02: equity 900.00 USD, drawdown 10.00%");

    const liveCard = screen.getByRole("article", { name: "Live performance" });
    expect(within(liveCard).getByText(/No live account is connected/)).toBeTruthy();
    expect(within(liveCard).queryByRole("img")).toBeNull();
  });

  it("shows an empty state before any daily value and an alert when the load fails", async () => {
    api.getPerformance.mockResolvedValue({
      environments: [{ ...paper, points: [], latest_equity: null, peak_equity: null, current_drawdown_pct: null, max_drawdown_pct: null, slippage: noSlippage }],
    });
    renderSection();
    expect(await screen.findByText(/No daily equity has been recorded for paper yet/)).toBeTruthy();
    cleanup();
    api.getPerformance.mockRejectedValue(new Error("down"));
    renderSection();
    expect((await screen.findByRole("alert")).textContent).toBe("Performance is unavailable.");
  });
});
