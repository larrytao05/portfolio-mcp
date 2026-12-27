import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { ApiError } from "./api/client";
import { quoteSourceLabel } from "./lib/portfolioDisplay";
import type { Position } from "./api/client";

const api = vi.hoisted(() => ({
  confirmOrderDraft: vi.fn(),
  createOrderDraft: vi.fn(),
  getConnections: vi.fn(),
  connectProvider: vi.fn(),
  disconnectProvider: vi.fn(),
  reactivateConnection: vi.fn(),
  updateAccountConnection: vi.fn(),
  getSnapTradePortal: vi.fn(),
  getAccount: vi.fn(),
  getActivity: vi.fn(),
  getAccounts: vi.fn(),
  getHealth: vi.fn(),
  getLatestRefresh: vi.fn(),
  getOverview: vi.fn(),
  getOverviewHistory: vi.fn(),
  getQuote: vi.fn(),
  getIntraday: vi.fn().mockRejectedValue(new Error("Unsupported chart")),
  getBrokerOrders: vi.fn().mockRejectedValue(new Error("Unsupported orders")),
  getTradingStatus: vi.fn(),
  getTradingSettings: vi.fn(),
  refreshPortfolio: vi.fn(),
  updateTradingSettings: vi.fn(),
  searchInstruments: vi.fn(),
  getOrders: vi.fn().mockResolvedValue({
    orders: [],
    next_cursor: null,
    refresh_groups: [],
    server_time: "2026-09-12T20:00:00Z",
  }),
  getOrderAudit: vi.fn().mockResolvedValue({
    events: [],
    next_cursor: null,
  }),
  refreshOrder: vi.fn(),
}));

vi.mock("./api/client", async (importOriginal) => ({
  ...api,
  ApiError: (await importOriginal<typeof import("./api/client")>()).ApiError,
}));

function renderApp(page = "overview") {
  window.location.hash = `#${page}`;
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, retryDelay: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>,
  );
}

function savedAccount(positions: Position[] = []) {
  return {
    account: {
      id: "schwab-taxable-demo",
      provider: "Schwab",
      label: "Schwab Taxable ••••4821",
      account_type: "taxable_brokerage",
      currency: "USD",
      refreshed_at: "2026-09-12T14:00:01+00:00",
      as_of: "2026-09-12",
      balances: {
        market_value: "3041.12",
        cost_basis: "2781.00",
        currency: "USD",
      },
      positions,
    },
  };
}

it.each([
  ["schwab_market_data", "Schwab market data"],
  ["fixture_market_data", "Fixture market data"],
  ["future_market_data", "Unknown source"],
  [null, "Unavailable"],
  ["", "Unavailable"],
  ["  ", "Unavailable"],
  [" schwab_market_data ", "Schwab market data"],
])("labels quote source %s", (source, label) => {
  expect(quoteSourceLabel(source)).toBe(label);
});

describe("App", () => {
  afterEach(cleanup);

  beforeEach(() => {
    vi.clearAllMocks();
    window.scrollTo = vi.fn();
    api.getConnections.mockResolvedValue({ configured: {}, accounts: [] });
    api.getHealth.mockResolvedValue({ status: "ok" });
    api.getAccounts.mockResolvedValue({ accounts: [] });
    api.getAccount.mockResolvedValue(savedAccount());
    api.getActivity.mockResolvedValue({
      activities: [],
      pagination: { limit: 50, offset: 0, total: 0 },
    });
    api.getLatestRefresh.mockResolvedValue({ refresh: null });
    api.searchInstruments.mockResolvedValue({ instruments: [] });
    api.getQuote.mockResolvedValue({ quote: null });
    api.getTradingStatus.mockResolvedValue({ providers: [], accounts: [] });
    api.getTradingSettings.mockResolvedValue({ settings: { live_trading_enabled: false, kill_switch_active: true, max_order_shares: null, max_order_notional_usd: null, updated_at: null, version: 0, effective_state: "Trading blocked", pilot_only: true, emergency_stop_active: false, block_reasons: [{ code: "trading_disabled", message: "Order submission is disabled." }], orders_environment: "paper" as const } });
    api.updateTradingSettings.mockResolvedValue({ settings: { live_trading_enabled: false, kill_switch_active: true, max_order_shares: null, max_order_notional_usd: null, updated_at: null, version: 1, effective_state: "Trading blocked", pilot_only: true, emergency_stop_active: false, block_reasons: [{ code: "trading_disabled", message: "Order submission is disabled." }], orders_environment: "paper" as const } });
    api.getOverview.mockResolvedValue({
      overview: {
        total_known_usd_value: null,
        cash_usd: null,
        buying_power_usd: null,
        as_of: null,
        refreshed_at: null,
        status: "empty",
        accounts: [],
        allocations: {
          account: { group_by: "account", denominator: "0", slices: [], included_count: 0, excluded_count: 0 },
          asset_class: { group_by: "asset_class", denominator: "0", slices: [], included_count: 0, excluded_count: 0 },
        },
        gain_loss: { unrealized_gain_loss: null, cost_basis: null, market_value: null, included_count: 0, excluded_count: 0 },
        exclusions: [],
        warnings: [],
        history: [],
      },
    });
    api.getOverviewHistory.mockResolvedValue({
      history: [],
    });
    api.createOrderDraft.mockResolvedValue({ draft: null });
    api.confirmOrderDraft.mockResolvedValue({ order: null });
    api.refreshPortfolio.mockResolvedValue({
      refresh: {
        id: 1,
        status: "success",
        started_at: "2026-09-12T14:00:00+00:00",
        completed_at: "2026-09-12T14:00:01+00:00",
        accounts_refreshed: 2,
        positions_refreshed: 9,
        daily_snapshots_recorded: 2,
        error_code: null,
        error_message: null,
        provider_outcomes: [],
        warnings: [],
      },
    });
  });

  it("keeps the real portfolio and the paper desk in separate views", async () => {
    renderApp();

    const view = await screen.findByRole("group", { name: "Portfolio view" });
    await waitFor(() => expect(api.getOverview).toHaveBeenLastCalledWith("real"));
    expect(view.textContent).toContain("Paper and sample money is not included.");
    fireEvent.click(screen.getByRole("button", { name: "Paper desk" }));
    await waitFor(() => expect(api.getOverview).toHaveBeenLastCalledWith("paper"));
    expect(api.getOverviewHistory).toHaveBeenLastCalledWith("paper");
    expect(view.textContent).toContain("Real balances are not included.");
  });

  it("opens on the paper desk when only paper accounts are connected", async () => {
    api.getConnections.mockResolvedValue({
      configured: {},
      accounts: [{ account_id: "paper", label: "Paper", connection_id: "conn", provider_route: "alpaca", environment: "paper", active: true, included: true, trade_enabled: false, version: 0 }],
    });
    renderApp();

    await waitFor(() => expect(api.getOverview).toHaveBeenLastCalledWith("paper"));
    expect(screen.getByRole("button", { name: "Paper desk" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("refreshes persisted portfolio data from the dashboard", async () => {
    renderApp();

    fireEvent.click(
      await screen.findByRole("button", { name: "Refresh portfolio" }),
    );

    await waitFor(() => expect(api.refreshPortfolio).toHaveBeenCalledOnce());
    expect(
      await screen.findByText(/Last refresh saved 2 accounts and 9 positions across all views/),
    ).toBeTruthy();
  });

  it("shows one page at a time and switches pages from navigation", async () => {
    const { container } = renderApp();
    await screen.findByRole("heading", { name: "Portfolio Dashboard" });
    const shown = () =>
      Array.from(container.querySelectorAll<HTMLElement>(".page"))
        .filter((page) => !page.hidden)
        .map((page) => page.dataset.page);
    const visit = (name: string) => {
      const link = screen.getByRole("link", { name });
      window.location.hash = link.getAttribute("href")!;
      fireEvent(window, new Event("hashchange"));
      return link;
    };
    expect(shown()).toEqual(["overview"]);
    expect(screen.getByRole("link", { name: "Overview" }).getAttribute("aria-current")).toBe("page");
    expect(container.querySelector("#positions")).toBeNull();
    expect(screen.getAllByRole("link").filter((link) => link.closest("nav"))).toHaveLength(12);

    expect(visit("Strategies").getAttribute("aria-current")).toBe("page");
    expect(shown()).toEqual(["strategies"]);
    expect(await screen.findByRole("heading", { name: "Strategies" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Portfolio overview" })).toBeNull();

    visit("Overview");
    expect(shown()).toEqual(["overview"]);
    expect(screen.getByRole("heading", { name: "Portfolio overview" })).toBeTruthy();
  });

  it("falls back to the overview page for an unknown address", async () => {
    const { container } = renderApp("nowhere");
    expect(await screen.findByRole("heading", { name: "Portfolio overview" })).toBeTruthy();
    expect(container.querySelectorAll(".page")).toHaveLength(1);
  });

  it("keeps an unsaved safeguard change when leaving the page and coming back", async () => {
    renderApp("settings");
    fireEvent.click(await screen.findByLabelText("Enable paper orders"));
    for (const page of ["#overview", "#settings"]) {
      window.location.hash = page;
      fireEvent(window, new Event("hashchange"));
    }
    expect((screen.getByLabelText("Enable paper orders") as HTMLInputElement).checked).toBe(true);
  });

  it("starts with visibly blocking trading safeguards", async () => {
    renderApp("settings");

    expect(await screen.findByText("Trading safeguards")).toBeTruthy();
    expect(screen.getByText("Trading blocked")).toBeTruthy();
    expect(screen.getByText("Order submission is disabled.")).toBeTruthy();
    expect(
      (screen.getByLabelText("Pilot order only") as HTMLInputElement).checked,
    ).toBe(true);
    expect(
      (screen.getByLabelText("Kill switch active") as HTMLInputElement).checked,
    ).toBe(true);
  });

  it("requires explicit confirmation before increasing trading authority", async () => {
    renderApp("settings");

    fireEvent.click(
      await screen.findByLabelText("Enable paper orders"),
    );
    expect(
      screen.getByLabelText("I confirm this increases trading authority"),
    ).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "Save safeguards" }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);

    fireEvent.click(
      screen.getByLabelText("I confirm this increases trading authority"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Save safeguards" }));

    await waitFor(() =>
      expect(api.updateTradingSettings).toHaveBeenCalledOnce(),
    );
    expect(api.updateTradingSettings.mock.calls[0]?.[0]).toEqual({
      live_trading_enabled: true,
      kill_switch_active: true,
      pilot_only: true,
      max_order_shares: null,
      max_order_notional_usd: null,
      version: 0,
    });
  });

  it("explains monitoring-only account capability without relying on color", async () => {
    api.getTradingStatus.mockResolvedValue({
      providers: [{ provider: "Fidelity", state: "healthy", observed_at: null, last_success_at: null, blocks: [] }],
      accounts: [{
        account_id: "fidelity-roth-demo", provider: "Fidelity", asset_classes: [],
        supported_sides: [], order_types: [], time_in_force: [], sizing_modes: [],
        preview_supported: false, cancellation_supported: false, observed_at: "2026-09-12T20:00:00+00:00",
        last_success_at: "2026-09-12T20:00:00+00:00", source: "fixture",
        blocks: [{ code: "monitoring_only", message: "This provider is available for monitoring only.", recovery_action: null }],
        is_stale: false, is_trade_capable: false,
      }],
    });
    renderApp("settings");

    expect(await screen.findByText("Execution status")).toBeTruthy();
    expect(await screen.findByText("Monitoring only")).toBeTruthy();
    expect(screen.getByText("Public account ID: fidelity-roth-demo")).toBeTruthy();
    expect(screen.getByText("This provider is available for monitoring only.")).toBeTruthy();
  });

  it("shows provider-level recovery guidance", async () => {
    api.getTradingStatus.mockResolvedValue({
      providers: [{
        provider: "Schwab", state: "authentication_required", observed_at: "2026-09-12T20:00:00+00:00", last_success_at: "2026-09-11T20:00:00+00:00",
        blocks: [{ code: "authentication_required", message: "Provider authentication is required.", recovery_action: "reconnect_provider" }],
      }],
      accounts: [],
    });
    renderApp("settings");

    expect(await screen.findByText("Provider authentication is required. reconnect_provider")).toBeTruthy();
    expect(screen.getByText(/Last successful observation/)).toBeTruthy();
  });

  it.each([
    ["UNKNOWN", /Reconciliation is required/, "schwab_market_data", "Schwab market data"],
    ["PARTIALLY_FILLED", /partially filled the order/, "fixture_market_data", "Fixture market data"],
    ["FILLED", /filled the order/, "future_market_data", "Unknown source"],
    ["FILLED", /filled the order/, null, "Unavailable"],
  ])("reviews and confirms a fake order with %s outcome", async (state, message, source, sourceLabel) => {
    api.getAccounts.mockResolvedValue({
      accounts: [
        {
          ...savedAccount().account,
          is_stale: false,
          source_refreshed_at: new Date().toISOString(),
        },
      ],
    });
    api.createOrderDraft.mockResolvedValue({
      draft: {
        id: "draft-1",
        account: {
          id: "schwab-taxable-demo",
          label: "Schwab Taxable ••••4821",
          provider: "Schwab",
        },
        instrument: {
          id: "us-etf:VTI",
          symbol: "VTI",
          name: "Vanguard Total Stock Market ETF",
          asset_class: "equity_etf",
        },
        instruction: {
          side: "buy",
          type: "limit",
          quantity: "1",
          limit_price: "333.33",
          time_in_force: "day",
        },
        quote: { observed_at: null, last_price: null, bid_price: null, ask_price: null, source },
        safety: {
          estimated_notional: "333.33",
          account_refreshed_at: "2026-09-12T20:00:00Z",
          capability_observed_at: "2026-09-12T20:00:00Z",
          capability_last_success_at: "2026-09-12T20:00:00Z",
        },
        warnings: ["preview_unavailable", "impact_unavailable"],
        fingerprint: "safe-fingerprint",
        created_at: "2026-09-12T20:00:00Z",
        expires_at: "2026-09-12T20:05:00Z",
      },
    });
    api.confirmOrderDraft.mockResolvedValue({
      order: {
        id: "order-1",
        draft_id: "draft-1",
        fingerprint: "safe-fingerprint",
        state,
        result: { code: state.toLowerCase(), message: state },
      },
    });
    api.searchInstruments.mockResolvedValue({
      instruments: [{
        id: "us-etf:VTI",
        symbol: "VTI",
        name: "Vanguard Total Stock Market ETF",
        asset_class: "equity_etf",
        exchange: null,
        currency: "USD",
      }],
    });
    renderApp("trade");

    await waitFor(() =>
      expect(
        within(screen.getByLabelText("Trade account")).getAllByRole("option", { name: "Schwab Taxable ••••4821" }),
      ).toHaveLength(1),
    );
    fireEvent.change(await screen.findByLabelText("Trade account"), {
      target: { value: "schwab-taxable-demo" },
    });
    fireEvent.change(screen.getByLabelText("Trade instrument search"), {
      target: { value: "VTI" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search trade instruments" }));
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Select VTI — Vanguard Total Stock Market ETF",
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Review fake order" }));
    await waitFor(() => expect(api.createOrderDraft).toHaveBeenCalledOnce());
    expect(await screen.findByRole("button", { name: "Confirm fake order" })).toBeTruthy();
    expect(screen.getByText("Canonical instrument ID")).toBeTruthy();
    expect(screen.getByText("us-etf:VTI")).toBeTruthy();
    expect(screen.getByText("Time in force")).toBeTruthy();
    expect(screen.getByText(sourceLabel, { selector: "dd" })).toBeTruthy();
    if (source) expect(screen.queryByText(source)).toBeNull();
    expect(screen.getByText(/Fake execution provider/)).toBeTruthy();
    expect(screen.getByText(/preview_unavailable/)).toBeTruthy();
    expect(screen.getByText("Estimated notional")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Confirm fake order" }));
    await waitFor(() => expect(api.confirmOrderDraft).toHaveBeenCalledWith("draft-1", "safe-fingerprint"));
    expect(await screen.findByText(message)).toBeTruthy();
    if (state === "UNKNOWN") expect(screen.queryByText(/retry/i)).toBeNull();
  });

  it("shows the final safeguard rejection reason", async () => {
    api.getAccounts.mockResolvedValue({
      accounts: [{ ...savedAccount().account, is_stale: false, source_refreshed_at: new Date().toISOString() }],
    });
    api.createOrderDraft.mockResolvedValue({
      draft: {
        id: "draft-1",
        account: { id: "schwab-taxable-demo", label: "Schwab Taxable ••••4821", provider: "Schwab" },
        instrument: { id: "us-etf:VTI", symbol: "VTI", name: "Vanguard Total Stock Market ETF", asset_class: "equity_etf" },
        instruction: { side: "buy", type: "market", quantity: "1", limit_price: null, time_in_force: "day" },
        quote: { observed_at: null, last_price: null, bid_price: null, ask_price: null, source: null },
        safety: { estimated_notional: "333.33", account_refreshed_at: null, capability_observed_at: null, capability_last_success_at: null },
        warnings: [], fingerprint: "safe-fingerprint", created_at: "2026-09-12T20:00:00Z", expires_at: "2026-09-12T20:05:00Z",
      },
    });
    api.searchInstruments.mockResolvedValue({ instruments: [{ id: "us-etf:VTI", symbol: "VTI", name: "Vanguard Total Stock Market ETF", asset_class: "equity_etf", exchange: null, currency: "USD" }] });
    api.confirmOrderDraft.mockResolvedValue({
      order: { id: "order-1", draft_id: "draft-1", fingerprint: "safe-fingerprint", state: "REJECTED", result: { code: "kill_switch_active", message: "The owner kill switch is active." } },
    });
    renderApp("trade");

    await waitFor(() => expect(within(screen.getByLabelText("Trade account")).getAllByRole("option", { name: "Schwab Taxable ••••4821" })).toHaveLength(1));
    fireEvent.change(screen.getByLabelText("Trade account"), { target: { value: "schwab-taxable-demo" } });
    fireEvent.change(screen.getByLabelText("Trade instrument search"), { target: { value: "VTI" } });
    fireEvent.click(screen.getByRole("button", { name: "Search trade instruments" }));
    fireEvent.click(await screen.findByRole("button", { name: "Select VTI — Vanguard Total Stock Market ETF" }));
    fireEvent.click(screen.getByRole("button", { name: "Review fake order" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm fake order" }));

    expect(await screen.findByText("The owner kill switch is active.")).toBeTruthy();
  });

  it("does not show a missing record or search loading while queries are inactive", async () => {
    api.getLatestRefresh.mockReturnValue(new Promise(() => {}));
    renderApp();
    expect(await screen.findByText("Loading saved record…")).toBeTruthy();
    expect(screen.queryByText("No saved record yet")).toBeNull();
    expect(screen.queryByText("Searching instruments…")).toBeNull();
    expect(screen.queryByText("Loading quote…")).toBeNull();
  });

  it("keeps saved account identity visible when detail loading fails", async () => {
    api.getAccounts.mockResolvedValue({
      accounts: [
        {
          ...savedAccount().account,
          is_stale: false,
          source_refreshed_at: new Date().toISOString(),
        },
      ],
    });
    api.getAccount.mockRejectedValue(new Error("unavailable"));
    renderApp("accounts");
    expect(
      await screen.findByText(/Saved account details are unavailable/),
    ).toBeTruthy();
    expect(
      screen.getByText("Schwab Taxable ••••4821", { selector: "strong" }),
    ).toBeTruthy();
  });

  it("keeps cached holdings visible when refreshing account details fails", async () => {
    api.getAccounts.mockResolvedValue({
      accounts: [
        {
          id: "schwab-taxable-demo",
          provider: "Schwab",
          label: "Schwab Taxable ••••4821",
          account_type: "taxable_brokerage",
          currency: "USD",
          is_stale: false,
          source_refreshed_at: new Date().toISOString(),
        },
      ],
    });
    api.getAccount
      .mockResolvedValueOnce(
        savedAccount([
          {
            account_id: "schwab-taxable-demo",
            as_of: "2026-09-12",
            symbol: "VTI",
            name: "Vanguard Total Stock Market ETF",
            asset_class: "equity_etf",
            quantity: "1",
            current_price: "333.33",
            market_value: "333.33",
            cost_basis: "300.00",
            gain_loss: "33.33",
            currency: "USD",
            is_stale: false,
            source_refreshed_at: "2026-09-12T14:00:01+00:00",
          },
        ]),
      )
      .mockRejectedValueOnce(new Error("unavailable"));
    renderApp("accounts");
    const accountScreen = within(screen.getByRole("region", { name: "Accounts" }));

    expect(
      await accountScreen.findByText(/Vanguard Total Stock Market ETF/),
    ).toBeTruthy();
    fireEvent.click(
      await screen.findByRole("button", { name: "Refresh portfolio" }),
    );

    expect(
      await accountScreen.findByText(/Saved account details are unavailable/),
    ).toBeTruthy();
    expect(
      accountScreen.getByText(/Vanguard Total Stock Market ETF/),
    ).toBeTruthy();
  });

  it("shows persisted coverage and warnings before any refresh action", async () => {
    api.getLatestRefresh.mockResolvedValue({
      refresh: {
        id: 8,
        status: "partial",
        completed_at: new Date().toISOString(),
        accounts_refreshed: 1,
        positions_refreshed: 2,
        provider_outcomes: [
          {
            provider: "Schwab",
            accounts_refreshed: 1,
            stale_accounts: 1,
            excluded_accounts: 2,
          },
        ],
        warnings: ["Two accounts could not be imported."],
      },
    });
    renderApp();
    expect(
      await screen.findByText("Two accounts could not be imported."),
    ).toBeTruthy();
    expect(screen.getByText(/1 refreshed, 1 stale, 2 excluded/)).toBeTruthy();
    expect(api.refreshPortfolio).not.toHaveBeenCalled();
  });

  it("marks an old successful refresh as stale", async () => {
    api.getLatestRefresh.mockResolvedValue({
      refresh: {
        id: 8,
        status: "success",
        completed_at: "2020-01-01T00:00:00Z",
        accounts_refreshed: 0,
        positions_refreshed: 0,
        provider_outcomes: [],
        warnings: [],
      },
    });
    renderApp();
    expect(await screen.findByText("Saved record is stale")).toBeTruthy();
    expect(screen.queryByText("Saved record is current")).toBeNull();
  });

  it("reports unavailable refresh status instead of claiming an empty record", async () => {
    api.getLatestRefresh.mockRejectedValue(new Error("unavailable"));
    renderApp();
    expect(
      await screen.findByText(/Saved record status is unavailable/),
    ).toBeTruthy();
    expect(screen.queryByText("No saved record yet")).toBeNull();
  });

  it("shows saved account details and lets holdings be filtered", async () => {
    api.getAccounts.mockResolvedValue({
      accounts: [
        {
          id: "schwab-taxable-demo",
          provider: "Schwab",
          label: "Schwab Taxable ••••4821",
          account_type: "taxable_brokerage",
          currency: "USD",
        },
      ],
    });
    api.getAccount.mockResolvedValue(
      savedAccount([
        {
          account_id: "schwab-taxable-demo",
          as_of: "2026-09-12",
          symbol: "VTI",
          name: "Vanguard Total Stock Market ETF",
          asset_class: "equity_etf",
          quantity: "9.123456789123456789",
          current_price: "333.33",
          market_value: "3041.12",
          cost_basis: "2781.00",
          gain_loss: "260.12",
          currency: "USD",
          is_stale: false,
          source_refreshed_at: "2026-09-12T14:00:01+00:00",
        },
        {
          account_id: "schwab-taxable-demo",
          as_of: "2026-09-12",
          symbol: "MISSING",
          name: "Missing price fund",
          asset_class: "fund",
          quantity: "1",
          current_price: null,
          market_value: null,
          cost_basis: null,
          gain_loss: null,
          currency: "USD",
          is_stale: false,
          source_refreshed_at: "2026-09-12T14:00:01+00:00",
        },
      ]),
    );
    api.getLatestRefresh.mockResolvedValue({
      refresh: {
        id: 1,
        status: "success",
        started_at: "2026-09-12T14:00:00+00:00",
        completed_at: "2026-09-12T14:00:01+00:00",
        accounts_refreshed: 1,
        positions_refreshed: 2,
        daily_snapshots_recorded: 1,
        error_code: null,
        error_message: null,
        provider_outcomes: [],
        warnings: [],
      },
    });

    renderApp("accounts");
    const accountScreen = within(screen.getByRole("region", { name: "Accounts" }));

    expect(
      await accountScreen.findByText("Schwab Taxable ••••4821", {
        selector: "strong",
      }),
    ).toBeTruthy();
    expect(await accountScreen.findByText(/9.123456789123456789/)).toBeTruthy();
    expect(accountScreen.getAllByText("Unavailable")).toHaveLength(4);
    fireEvent.change(accountScreen.getByLabelText("Filter holdings"), {
      target: { value: "VTI" },
    });
    expect(accountScreen.queryByText("MISSING", { selector: "strong" })).toBeNull();
    expect(accountScreen.getByText("VTI", { selector: "strong" })).toBeTruthy();
    expect(accountScreen.getByText(/Vanguard Total Stock Market ETF/)).toBeTruthy();
  });

  it("shows an empty account and marks stale saved data", async () => {
    api.getAccounts.mockResolvedValue({
      accounts: [
        {
          id: "schwab-taxable-demo",
          provider: "Schwab",
          label: "Schwab Taxable ••••4821",
          account_type: "taxable_brokerage",
          currency: "USD",
        },
      ],
    });
    api.getAccount.mockResolvedValue({
      account: {
        ...savedAccount().account,
        refreshed_at: "2020-01-02T00:00:00+00:00",
        as_of: null,
        balances: { market_value: "0", cost_basis: "0", currency: "USD" },
        positions: [],
      },
    });

    renderApp("accounts");

    expect(
      await screen.findByText("This account has no saved holdings."),
    ).toBeTruthy();
    expect(screen.getAllByText(/Stale saved data/).length).toBeGreaterThan(0);
  });

  it("sorts fractional and negative holding values numerically", async () => {
    api.getAccounts.mockResolvedValue({
      accounts: [
        {
          id: "schwab-taxable-demo",
          provider: "Schwab",
          label: "Schwab Taxable ••••4821",
          account_type: "taxable_brokerage",
          currency: "USD",
        },
      ],
    });
    api.getAccount.mockResolvedValue(
      savedAccount([
        {
          account_id: "schwab-taxable-demo",
          as_of: "2026-09-12",
          symbol: "HIGH",
          name: "High fractional holding",
          asset_class: "equity",
          quantity: "2.9",
          current_price: "1",
          market_value: "1",
          cost_basis: "1",
          gain_loss: "1",
          currency: "USD",
          is_stale: false,
          source_refreshed_at: "2026-09-12T14:00:01+00:00",
        },
        {
          account_id: "schwab-taxable-demo",
          as_of: "2026-09-12",
          symbol: "LOW",
          name: "Low fractional holding",
          asset_class: "equity",
          quantity: "2.10",
          current_price: "1",
          market_value: "1",
          cost_basis: "1",
          gain_loss: "-1.5",
          currency: "USD",
          is_stale: false,
          source_refreshed_at: "2026-09-12T14:00:01+00:00",
        },
      ]),
    );

    renderApp("accounts");
    const accountScreen = within(screen.getByRole("region", { name: "Accounts" }));

    fireEvent.click(
      await accountScreen.findByRole("button", { name: "Sort by Quantity" }),
    );
    expect(
      accountScreen
        .getAllByRole("row")
        .slice(1)
        .map((row) => row.textContent),
    ).toEqual([
      expect.stringContaining("LOW"),
      expect.stringContaining("HIGH"),
    ]);

    fireEvent.click(accountScreen.getByRole("button", { name: "Sort by Gain/loss" }));
    expect(
      accountScreen
        .getAllByRole("row")
        .slice(1)
        .map((row) => row.textContent),
    ).toEqual([
      expect.stringContaining("LOW"),
      expect.stringContaining("HIGH"),
    ]);
  });

  it("discloses stale provider data after a partial refresh", async () => {
    api.refreshPortfolio.mockResolvedValue({
      refresh: {
        id: 2,
        status: "partial",
        started_at: "2026-09-12T15:00:00+00:00",
        completed_at: "2026-09-12T15:00:01+00:00",
        accounts_refreshed: 1,
        positions_refreshed: 5,
        daily_snapshots_recorded: 1,
        error_code: null,
        error_message: null,
        provider_outcomes: [],
        warnings: ["Schwab data is stale; last successful data is shown."],
      },
    });

    renderApp();
    fireEvent.click(
      await screen.findByRole("button", { name: "Refresh portfolio" }),
    );

    expect(await screen.findByText(/Refresh partial/)).toBeTruthy();
    expect(
      await screen.findByText(
        "Schwab data is stale; last successful data is shown.",
      ),
    ).toBeTruthy();
  });

  it("keeps saved data visible after a failed refresh", async () => {
    api.getAccounts.mockResolvedValue({
      accounts: [
        {
          id: "schwab-taxable-demo",
          provider: "Schwab",
          label: "Schwab Taxable ••••4821",
          account_type: "taxable_brokerage",
          currency: "USD",
          is_stale: true,
          source_refreshed_at: "2026-09-12T14:00:01+00:00",
        },
      ],
    });
    api.getLatestRefresh.mockResolvedValue({
      refresh: {
        id: 2,
        status: "failed",
        started_at: "2026-09-12T15:00:00+00:00",
        completed_at: "2026-09-12T15:00:01+00:00",
        accounts_refreshed: 0,
        positions_refreshed: 0,
        daily_snapshots_recorded: 0,
        error_code: "provider_error",
        error_message: "Fixture provider is unavailable",
        provider_outcomes: [],
        warnings: ["Schwab data is stale; last successful data is shown."],
      },
    });
    api.refreshPortfolio.mockResolvedValue({
      refresh: {
        id: 2,
        status: "failed",
        started_at: "2026-09-12T15:00:00+00:00",
        completed_at: "2026-09-12T15:00:01+00:00",
        accounts_refreshed: 0,
        positions_refreshed: 0,
        daily_snapshots_recorded: 0,
        error_code: "provider_error",
        error_message: "Fixture provider is unavailable",
        provider_outcomes: [],
        warnings: ["Schwab data is stale; last successful data is shown."],
      },
    });

    renderApp("accounts");
    fireEvent.click(
      await screen.findByRole("button", { name: "Refresh portfolio" }),
    );

    expect(
      (await screen.findAllByText(/Refresh failed/)).length,
    ).toBeGreaterThan(0);
    expect(
      (await screen.findAllByText(/Stale saved data/)).length,
    ).toBeGreaterThan(0);
    expect(
      await screen.findByText(
        "Schwab data is stale; last successful data is shown.",
      ),
    ).toBeTruthy();
  });

  it("shows an empty filtered activity feed", async () => {
    renderApp("activity");

    expect(
      await screen.findByText("No activity matches these filters."),
    ).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Activity symbol"), {
      target: { value: "NOT-A-SYMBOL" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Apply activity filters" }),
    );

    await waitFor(() =>
      expect(api.getActivity).toHaveBeenLastCalledWith(
        expect.objectContaining({ symbol: "NOT-A-SYMBOL" }),
      ),
    );
  });

  it("shows populated activity and navigates between pages", async () => {
    api.getActivity.mockImplementation(({ offset = 0 }) =>
      Promise.resolve({
        activities: [
          {
            id: offset + 1,
            account: {
              id: "schwab-taxable-demo",
              label: "Schwab Taxable ••••4821",
            },
            provider: "Schwab",
            occurred_on: "2026-09-12",
            occurred_at: "2026-09-12T14:00:00+00:00",
            type: "TRADE",
            symbol: offset === 0 ? "VTI" : "VXUS",
            description: "Fixture trade",
            quantity: "1",
            amount: "100",
            fees: "0",
            currency: "USD",
            imported_at: "2026-09-12T14:01:00+00:00",
          },
        ],
        pagination: { limit: 50, offset, total: 51 },
      }),
    );

    renderApp("activity");

    expect(await screen.findByText(/VTI/)).toBeTruthy();
    expect(screen.getByText("Showing 1-50 of 51")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Next activity page" }));
    expect(await screen.findByText(/VXUS/)).toBeTruthy();
    expect(screen.getByText("Showing 51-51 of 51")).toBeTruthy();
    fireEvent.click(
      screen.getByRole("button", { name: "Previous activity page" }),
    );
    expect(await screen.findByText(/VTI/)).toBeTruthy();
  });

  it.each([
    ["fixture_market_data", "Fixture market data"],
    ["schwab_market_data", "Schwab"],
    ["future_market_data", "Unknown source"],
    ["", "Unavailable"],
  ])("shows no-match and unavailable quote states for %s", async (source, label) => {
    api.searchInstruments
      .mockResolvedValueOnce({ instruments: [] })
      .mockResolvedValueOnce({
        instruments: [
          {
            id: "us-fund:FIXTURE_UNAVAILABLE",
            symbol: "FIXTURE_UNAVAILABLE",
            name: "Fixture Unavailable Price Fund",
            asset_class: "mutual_fund",
            exchange: null,
            currency: "USD",
          },
        ],
      });
    api.getQuote.mockResolvedValue({
      quote: {
        instrument: {
          id: "us-fund:FIXTURE_UNAVAILABLE",
          symbol: "FIXTURE_UNAVAILABLE",
          name: "Fixture Unavailable Price Fund",
          asset_class: "mutual_fund",
          exchange: null,
          currency: "USD",
        },
        source,
        observed_at: "2026-09-12T20:00:00+00:00",
        last_price: null,
        bid_price: null,
        ask_price: null,
        currency: "USD",
      },
    });
    renderApp("market-data");

    const input = screen.getByLabelText("Search instruments");
    fireEvent.change(input, { target: { value: "not-a-symbol" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(await screen.findByText(/No instruments found\./)).toBeTruthy();

    fireEvent.change(input, { target: { value: "unavailable" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    fireEvent.click(
      await screen.findByRole("button", { name: /FIXTURE_UNAVAILABLE/ }),
    );

    const quote = await screen.findByRole("article", {
      name: "Instrument quote",
    });
    expect(quote.textContent).toContain(
      "Canonical identity: us-fund:FIXTURE_UNAVAILABLE",
    );
    expect(quote.textContent).toContain(`Source: ${label}`);
    if (source) expect(quote.textContent).not.toContain(source);
    expect(quote.textContent).toContain("unavailable USD");
    expect(await screen.findByText(/Observed:/)).toBeTruthy();
  });

  it("shows a safe message when a provider-backed search fails", async () => {
    api.searchInstruments.mockRejectedValue(new Error("provider failure"));
    renderApp("market-data");

    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(
      await screen.findByText(/Instrument search is unavailable\./),
    ).toBeTruthy();
    expect(screen.queryByText("provider failure")).toBeNull();
    api.searchInstruments.mockResolvedValue({ instruments: [] });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/No instruments found\./)).toBeTruthy();
    expect(api.searchInstruments).toHaveBeenCalledTimes(5);
  });

  it("shows a provider search error and allows a manual retry", async () => {
    api.searchInstruments.mockRejectedValueOnce(
      new ApiError(503, "Repair backend certificate trust.", "provider_tls_verification_failed"),
    );
    renderApp("market-data");

    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    expect((await screen.findByText("Repair backend certificate trust.")).getAttribute("role")).toBe("alert");
    expect(api.searchInstruments).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/No instruments found\./)).toBeTruthy();
    expect(api.searchInstruments).toHaveBeenCalledTimes(2);
  });

  it("shows a provider quote error and allows selecting the same instrument again", async () => {
    api.searchInstruments.mockResolvedValue({
      instruments: [{
        id: "us-etf:VTI", symbol: "VTI", name: "Vanguard Total Stock Market ETF",
        asset_class: "equity_etf", exchange: null, currency: "USD",
      }],
    });
    api.getQuote.mockRejectedValueOnce(
      new ApiError(503, "Repair backend certificate trust.", "provider_tls_verification_failed"),
    );
    renderApp("market-data");

    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    const instrument = await screen.findByRole("button", { name: /VTI.*Vanguard Total Stock Market ETF/ });
    fireEvent.click(instrument);
    expect((await screen.findByText("Repair backend certificate trust.")).getAttribute("role")).toBe("alert");
    expect(api.getQuote).toHaveBeenCalledTimes(1);

    api.getQuote.mockResolvedValue({ quote: null });
    fireEvent.click(instrument);
    await waitFor(() => expect(api.getQuote).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText("Repair backend certificate trust.")).toBeNull());
  });

  it("shows the trade search error and allows a manual retry", async () => {
    api.searchInstruments.mockRejectedValueOnce(
      new ApiError(401, "Reauthorize the Schwab account.", "schwab_reauthorization_required"),
    );
    renderApp("trade");

    fireEvent.change(screen.getByLabelText("Trade instrument search"), { target: { value: "VTI" } });
    fireEvent.click(screen.getByRole("button", { name: "Search trade instruments" }));
    expect((await screen.findByText("Reauthorize the Schwab account.")).getAttribute("role")).toBe("alert");
    expect(api.searchInstruments).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Search trade instruments" }));
    await waitFor(() => expect(api.searchInstruments).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText("Reauthorize the Schwab account.")).toBeNull());
  });

  it("renders fresh overview with total known USD value, asset class, security type, account contributions, cash, and gain/loss", async () => {
    api.getOverview.mockResolvedValue({
      overview: {
        total_known_usd_value: "125000.50",
        cash_usd: "25000.50",
        buying_power_usd: "25000.50",
        as_of: "2026-09-15",
        refreshed_at: "2026-09-15T18:00:00Z",
        status: "fresh",
        accounts: [
          {
            account_id: "schwab-taxable-demo",
            label: "Schwab Taxable ••••4821",
            provider: "Schwab",
            account_type: "taxable_brokerage",
            currency: "USD",
            market_value: "125000.50",
            is_stale: false,
            percentage_of_total: "1.0000",
            percentage_of_total_display: "100.00%",
          },
        ],
        allocations: {
          account: {
            group_by: "account",
            denominator: "125000.50",
            slices: [
              {
                key: "schwab-taxable-demo",
                label: "Schwab Taxable ••••4821",
                amount: "125000.50",
                percentage: "1.0000",
                percentage_display: "100.00%",
                position_count: 10,
              },
            ],
            included_count: 10,
            excluded_count: 0,
          },
          asset_class: {
            group_by: "asset_class",
            denominator: "125000.50",
            slices: [
              {
                key: "equity",
                label: "Equities",
                amount: "100000.00",
                percentage: "0.8000",
                percentage_display: "80.00%",
                position_count: 8,
              },
              {
                key: "cash",
                label: "Cash",
                amount: "25000.50",
                percentage: "0.2000",
                percentage_display: "20.00%",
                position_count: 2,
              },
            ],
            included_count: 10,
            excluded_count: 0,
          },
          security_type: {
            group_by: "security_type",
            denominator: "125000.50",
            slices: [
              {
                key: "common_stock",
                label: "Common Stock",
                amount: "100000.00",
                percentage: "0.8000",
                percentage_display: "80.00%",
                position_count: 8,
              },
            ],
            included_count: 8,
            excluded_count: 0,
          },
        },
        gain_loss: {
          unrealized_gain_loss: "15000.25",
          cost_basis: "110000.25",
          market_value: "125000.50",
          included_count: 8,
          excluded_count: 2,
        },
        exclusions: [],
        warnings: [],
        history: [],
      },
    });

    renderApp();

    expect((await screen.findAllByText("125,000.50 USD")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("fresh", { selector: ".status" }).length).toBeGreaterThan(0);
    expect(screen.getByText(/As of 2026-09-15/)).toBeTruthy();
    expect(screen.getByText("Equities")).toBeTruthy();
    expect(screen.getAllByText("100,000.00 USD").length).toBeGreaterThan(0);
    expect(screen.getAllByText("80.00%").length).toBeGreaterThan(0);
    expect(screen.getByText("15,000.25 USD")).toBeTruthy();
    expect(screen.getByText("110,000.25 USD")).toBeTruthy();
    expect(screen.getByText(/8 of 10 positions with cost basis/)).toBeTruthy();

    expect(screen.getAllByText("Cash").length).toBeGreaterThan(0);
    expect(screen.getByText("Buying power")).toBeTruthy();
    expect(screen.getAllByText("25,000.50 USD").length).toBeGreaterThan(0);

    expect(screen.getByText("By Security Type")).toBeTruthy();
    expect(screen.getByText("Common Stock")).toBeTruthy();

    expect(screen.getByText("Account contributions")).toBeTruthy();
    expect(screen.getAllByText("100.00%").length).toBeGreaterThan(0);
  });

  it("renders partial/stale overview with warnings, exclusions callout, and stale account contributions", async () => {
    api.getOverview.mockResolvedValue({
      overview: {
        total_known_usd_value: "50000.00",
        cash_usd: null,
        buying_power_usd: null,
        as_of: "2026-09-15",
        refreshed_at: "2026-09-15T18:00:00Z",
        status: "partial",
        accounts: [
          {
            account_id: "fidelity-demo",
            label: "Fidelity Brokerage ••••9999",
            provider: "Fidelity",
            account_type: "taxable_brokerage",
            currency: "USD",
            market_value: "10000.00",
            is_stale: true,
            percentage_of_total: null,
          },
        ],
        allocations: {
          account: { group_by: "account", denominator: "50000.00", slices: [], included_count: 1, excluded_count: 2 },
          asset_class: { group_by: "asset_class", denominator: "50000.00", slices: [], included_count: 1, excluded_count: 2 },
        },
        gain_loss: { unrealized_gain_loss: null, cost_basis: null, market_value: null, included_count: 0, excluded_count: 3 },
        exclusions: [
          {
            reason: "unsupported_currency",
            symbol: "BNS.TO",
            account_id: "cad-account",
            details: "Holding in CAD is excluded from USD total",
          },
          {
            reason: "missing_market_value",
            symbol: "PRIVATE_FUND",
            account_id: "schwab-taxable-demo",
            details: "Missing market quote from provider",
          },
          {
            reason: "provider_failed",
            symbol: null,
            account_id: "fidelity-demo",
            details: "Fidelity provider authentication failed",
          },
          {
            reason: "stale_account",
            symbol: null,
            account_id: "fidelity-demo",
            details: "Account fidelity-demo is stale; excluded from total",
          },
        ],
        warnings: ["Provider Schwab sync incomplete; previous records retained."],
        history: [],
      },
    });

    renderApp();

    expect(await screen.findByText("Provider Schwab sync incomplete; previous records retained.")).toBeTruthy();
    expect(screen.getByText("partial", { selector: ".status" })).toBeTruthy();
    expect(screen.getByText("Exclusions & Limitations")).toBeTruthy();
    expect(screen.getByText(/BNS\.TO/)).toBeTruthy();
    expect(screen.getByText(/Holding in CAD is excluded from USD total/)).toBeTruthy();
    expect(screen.getByText(/PRIVATE_FUND/)).toBeTruthy();
    expect(screen.getByText(/Missing market quote from provider/)).toBeTruthy();
    expect(screen.getByText(/Fidelity provider authentication failed/)).toBeTruthy();
    expect(screen.getByText(/Account fidelity-demo is stale/)).toBeTruthy();
    expect(screen.getByText("Excluded (Stale)")).toBeTruthy();
  });

  it("renders empty overview state gracefully", async () => {
    api.getOverview.mockResolvedValue({
      overview: {
        total_known_usd_value: null,
        cash_usd: null,
        buying_power_usd: null,
        as_of: null,
        refreshed_at: null,
        status: "empty",
        accounts: [],
        allocations: {
          account: { group_by: "account", denominator: "0", slices: [], included_count: 0, excluded_count: 0 },
          asset_class: { group_by: "asset_class", denominator: "0", slices: [], included_count: 0, excluded_count: 0 },
        },
        gain_loss: { unrealized_gain_loss: null, cost_basis: null, market_value: null, included_count: 0, excluded_count: 0 },
        exclusions: [],
        warnings: [],
        history: [],
      },
    });

    renderApp();

    expect(await screen.findByText(/No accounts refreshed yet/)).toBeTruthy();
  });

  it("says an empty view has no connected accounts instead of asking for a refresh", async () => {
    api.getConnections.mockResolvedValue({
      configured: {},
      accounts: [{ account_id: "paper", label: "Paper", connection_id: "conn", provider_route: "alpaca", environment: "paper", active: true, included: true, trade_enabled: false, version: 0 }],
    });
    const { overview } = await api.getOverview();
    api.getOverview.mockResolvedValue({ overview: { ...overview, status: "empty" } });
    renderApp();

    fireEvent.click(await screen.findByRole("button", { name: "Real portfolio" }));
    expect(await screen.findByText("No real accounts are connected, so this view is empty.")).toBeTruthy();
    expect(screen.queryByText(/No accounts refreshed yet/)).toBeNull();
  });

  it("renders recorded daily history using #58 date contract preserving date gaps", async () => {
    api.getOverview.mockResolvedValue({
      overview: {
        total_known_usd_value: "10500.00",
        cash_usd: null,
        buying_power_usd: null,
        as_of: "2026-09-14",
        refreshed_at: "2026-09-14T18:00:00Z",
        status: "fresh",
        accounts: [],
        allocations: {
          account: { group_by: "account", denominator: "10500.00", slices: [], included_count: 2, excluded_count: 0 },
          asset_class: { group_by: "asset_class", denominator: "10500.00", slices: [], included_count: 2, excluded_count: 0 },
        },
        gain_loss: { unrealized_gain_loss: null, cost_basis: null, market_value: null, included_count: 0, excluded_count: 0 },
        exclusions: [],
        warnings: [],
        history: [],
      },
    });
    api.getOverviewHistory.mockResolvedValue({
      history: [
        {
          date: "2026-09-10",
          snapshot_date: "2026-09-10",
          value: "10000.00",
          currency: "USD",
          accounts_count: 1,
          accounts_total: 2,
          is_complete: false,
        },
        {
          date: "2026-09-14",
          snapshot_date: "2026-09-14",
          value: "10500.00",
          currency: "USD",
          accounts_count: 2,
          accounts_total: 2,
          is_complete: true,
        },
      ],
    });

    renderApp();
    fireEvent.click(await screen.findByText("Portfolio breakdown & recorded history", { selector: "summary" }));
    const historyScreen = within(screen.getByRole("region", { name: "Recorded value history table" }));

    expect(await historyScreen.findByText("2026-09-10")).toBeTruthy();
    expect(historyScreen.getByText("10,000.00 USD")).toBeTruthy();
    expect(historyScreen.getByText("1 of 2 accounts")).toBeTruthy();
    expect(historyScreen.getByText("Incomplete")).toBeTruthy();
    expect(historyScreen.getByText("2026-09-14")).toBeTruthy();
    expect(historyScreen.getAllByText("10,500.00 USD").length).toBeGreaterThan(0);
    expect(historyScreen.getByText("2 of 2 accounts")).toBeTruthy();
    expect(historyScreen.getByText(/Gap in recorded history/)).toBeTruthy();
  });
  it("reports an unavailable safeguard read instead of permanent loading", async () => {
    api.getTradingSettings.mockRejectedValue(new Error("Service unavailable"));
    renderApp("settings");
    expect(await screen.findByText("Trading safeguards are unavailable. Reload to try again.")).toBeTruthy();
    expect(screen.queryByText("Loading trading safeguards…")).toBeNull();
  });

});
