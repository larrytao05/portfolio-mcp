import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ResearchSection } from "./ResearchSection";
import type { Memo } from "./researchApi";

const api = vi.hoisted(() => ({ getMemos: vi.fn() }));
vi.mock("./researchApi", () => api);

const base = { token_name: "research-bot", as_of: "2026-12-08", created_at: "2026-12-08T14:00:00+00:00" };
const memos: Memo[] = [
  {
    ...base, id: 3, memo_role: "research", symbol: "VTI", regime: null, score: "-0.35", earnings_flag: true,
    confidence: "0.6", summary: "Trend intact.", catalysts: { bull: ["Revisions rising"], bear: ["Rates above 5%"] },
    invalidation_rule: "Close below the 200-day average", sources: ["https://www.sec.gov/filing"],
  },
  {
    ...base, id: 1, memo_role: "macro", symbol: null, regime: "risk_on", score: null, earnings_flag: null,
    confidence: "0.7", summary: "SPY above its 200-day average.", catalysts: null, invalidation_rule: null, sources: [],
  },
];

function renderSection() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><ResearchSection /></QueryClientProvider>);
}

describe("ResearchSection", () => {
  beforeEach(() => {
    api.getMemos.mockImplementation(async (role: string | null) => ({
      memos: memos.filter((memo) => !role || memo.memo_role === role),
      next_before_id: null,
    }));
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("shows each memo with the score and confidence the bot wrote", async () => {
    renderSection();
    const thesis = await screen.findByRole("article", { name: "Research memo VTI as of 2026-12-08" });
    expect(within(thesis).getByText("-0.35").className).toContain("negative-value");
    expect(within(thesis).getByText("0.6")).toBeTruthy();
    expect(within(thesis).getByText("Revisions rising")).toBeTruthy();
    expect(within(thesis).getByText("Close below the 200-day average")).toBeTruthy();
    expect(within(thesis).getByRole("note").textContent).toContain("Earnings are close for VTI");
    expect(within(thesis).getByRole("link").getAttribute("href")).toBe("https://www.sec.gov/filing");

    const macro = screen.getByRole("article", { name: "Macro memo Risk on as of 2026-12-08" });
    expect(within(macro).queryByText("Score")).toBeNull();
    expect(within(macro).getByText("0.7")).toBeTruthy();
  });

  it("filters by memo type and names the empty type", async () => {
    renderSection();
    await screen.findByRole("list", { name: "Memos" });
    fireEvent.change(screen.getByLabelText("Memo type"), { target: { value: "post_trade_review" } });
    expect(await screen.findByText("No post-trade review memos have been written yet.")).toBeTruthy();
    expect(api.getMemos).toHaveBeenLastCalledWith("post_trade_review");
  });

  it("shows an empty state before any memo exists and an alert when the load fails", async () => {
    api.getMemos.mockResolvedValue({ memos: [], next_before_id: null });
    renderSection();
    expect(await screen.findByText("No memos have been written yet.")).toBeTruthy();
    cleanup();
    api.getMemos.mockRejectedValue(new Error("down"));
    renderSection();
    expect((await screen.findByRole("alert")).textContent).toBe("Memos are unavailable.");
  });
});
