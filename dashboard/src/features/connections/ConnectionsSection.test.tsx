import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import { ConnectionsSection } from "./ConnectionsSection";

const api = vi.hoisted(() => ({
  getConnections: vi.fn(), connectProvider: vi.fn(), disconnectProvider: vi.fn(),
  getSnapTradePortal: vi.fn(), reactivateConnection: vi.fn(), refreshPortfolio: vi.fn(), updateAccountConnection: vi.fn(),
  linkAlpacaPaper: vi.fn(), replaceConnectionCredentials: vi.fn(), saveSnapTradeSetup: vi.fn(),
  ApiError: class ApiError extends Error { constructor(public status: number, message: string) { super(message); } },
}));
vi.mock("../../api/client", () => api);
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const option = (id: string, name: string, access: string, available: boolean, setup_status = "needs_setup") => ({
  id, name, access, summary: `${name} summary`, available,
  setup_status: available ? "ready" : setup_status,
  reason: available ? null : `${name} is not configured on this server.`,
  next_steps: available ? [] : [`Set up ${name}.`],
});
const options = (ready: { alpaca_paper?: boolean; snaptrade?: boolean; fixture?: boolean } = {}) => [
  option("alpaca_paper", "Alpaca paper", "paper", ready.alpaca_paper !== false),
  option("schwab", "Charles Schwab", "read_only", ready.snaptrade === true),
  option("fidelity", "Fidelity", "read_only", ready.snaptrade === true),
  option("fixture", "Sample accounts", "sample", ready.fixture === true),
  option("other_brokerage", "Other brokerages", "read_only", false, "not_supported"),
  option("csv_import", "CSV import", "manual_snapshot", false, "planned"),
];

it("requires an explicit verification action to restore a disconnected SnapTrade connection", async () => {
  api.getConnections.mockResolvedValue({ configured: { snaptrade: true }, options: options({ snaptrade: true }), accounts: [{ account_id: "fictional", label: "Fixture account", connection_id: "snaptrade:auth", provider_route: "snaptrade", active: false, included: true, trade_enabled: false, version: 1 }] });
  api.reactivateConnection.mockResolvedValue({ status: "connected" });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ConnectionsSection /></QueryClientProvider>);
  expect(await screen.findByText("Fixture account")).toBeTruthy();
  expect(api.reactivateConnection).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Verify and restore connection" }));
  await waitFor(() => expect(api.reactivateConnection.mock.calls[0]?.[0]).toBe("snaptrade:auth"));
});

it("shows affected accounts and requires confirmation before disconnect", async () => {
  api.getConnections.mockResolvedValue({ configured: { fixture: true }, options: options({ fixture: true }), accounts: [
    { account_id: "one", label: "First account", connection_id: "fixture", provider_route: "fixture", active: true, included: true, trade_enabled: false, version: 0 },
    { account_id: "two", label: "Second account", connection_id: "fixture", provider_route: "fixture", active: true, included: true, trade_enabled: false, version: 0 },
  ] });
  api.disconnectProvider.mockResolvedValue({});
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const orders = vi.fn().mockResolvedValue({ orders: [] });
  const cancellations = vi.fn().mockResolvedValue({ cancellations: [] });
  const listed = vi.fn().mockResolvedValueOnce({ accounts: [{ id: "one" }, { id: "two" }] }).mockImplementation(() => new Promise((resolve) => setTimeout(() => resolve({ accounts: [] }), 50)));
  const Read = ({ id }: { id: string }) => {
    useQuery({ queryKey: ["broker-orders", id, "VTI", "open"], queryFn: orders });
    useQuery({ queryKey: ["cancellations", id], queryFn: cancellations });
    return null;
  };
  const Reads = () => {
    const query = useQuery({ queryKey: ["accounts"], queryFn: listed });
    return <>{query.isFetching ? "" : ""}{(query.data?.accounts ?? []).map((account: { id: string }) => <Read key={account.id} id={account.id} />)}</>;
  };
  render(<QueryClientProvider client={client}><Reads /><ConnectionsSection /></QueryClientProvider>);
  const buttons = await screen.findAllByRole("button", { name: "Disconnect provider" });
  fireEvent.click(buttons[0]);
  expect(screen.getByRole("group", { name: "Confirm disconnect" }).textContent).toContain("First account");
  expect(screen.getByRole("group", { name: "Confirm disconnect" }).textContent).toContain("Second account");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(api.disconnectProvider).not.toHaveBeenCalled();
  fireEvent.click(buttons[0]);
  fireEvent.click(screen.getByRole("button", { name: "Confirm disconnect" }));
  await waitFor(() => expect(api.disconnectProvider.mock.calls[0]?.[0]).toBe("fixture"));
  await waitFor(() => expect(api.getConnections.mock.calls.length).toBeGreaterThan(1));
  await waitFor(() => expect(listed).toHaveBeenCalledTimes(2));
  expect(orders).toHaveBeenCalledTimes(2);
  expect(cancellations).toHaveBeenCalledTimes(2);
});

const KEY = "PKSENTINELAPIKEY0001";
const SECRET = "SECRETSENTINELVALUE000000000000000000001";

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ConnectionsSection /></QueryClientProvider>);
  return client;
}

function fillKeys(form: HTMLElement) {
  fireEvent.change(form.querySelector("input[name=alpaca-paper-key]")!, { target: { value: KEY } });
  fireEvent.change(form.querySelector("input[name=alpaca-paper-secret]")!, { target: { value: SECRET } });
}

it("links an Alpaca paper account, clears the keys and refreshes the portfolio", async () => {
  api.getConnections.mockResolvedValue({ configured: {}, options: options({}), accounts: [] });
  api.linkAlpacaPaper.mockResolvedValue({});
  api.refreshPortfolio.mockResolvedValue({});
  const client = renderSection();
  const form = await screen.findByRole("form", { name: "Link Alpaca paper account" });
  expect(screen.getByText(/No Alpaca paper account linked yet/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Connect Alpaca" })).toBeNull();
  expect(screen.queryByText(/Server credentials/)).toBeNull();
  fillKeys(form);
  expect(form.querySelector<HTMLInputElement>("input[name=alpaca-paper-secret]")!.type).toBe("password");
  fireEvent.click(screen.getByRole("button", { name: "Link paper account" }));
  await waitFor(() => expect(api.refreshPortfolio).toHaveBeenCalledTimes(1));
  expect(api.linkAlpacaPaper).toHaveBeenCalledWith({ apiKey: KEY, secretKey: SECRET });
  expect(api.linkAlpacaPaper.mock.invocationCallOrder[0]).toBeLessThan(api.refreshPortfolio.mock.invocationCallOrder[0]);
  for (const input of form.querySelectorAll("input")) expect(input.value).toBe("");
  expect(JSON.stringify(client.getMutationCache().getAll().map((m) => m.state.variables))).not.toContain(SECRET);
  expect(JSON.stringify(client.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]))).not.toContain(SECRET);
});

it("shows a safe error and clears keys when Alpaca rejects them", async () => {
  api.getConnections.mockResolvedValue({ configured: {}, options: options({}), accounts: [] });
  api.linkAlpacaPaper.mockRejectedValue(new api.ApiError(422, `bad ${SECRET}`));
  renderSection();
  const form = await screen.findByRole("form", { name: "Link Alpaca paper account" });
  fillKeys(form);
  fireEvent.click(screen.getByRole("button", { name: "Link paper account" }));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("Alpaca rejected these keys");
  expect(document.body.textContent).not.toContain(SECRET);
  for (const input of form.querySelectorAll("input")) expect(input.value).toBe("");
  expect(api.refreshPortfolio).not.toHaveBeenCalled();
});

it("relinks a connection that requires it with its credential version", async () => {
  api.getConnections.mockResolvedValue({ configured: {}, options: options({}), accounts: [
    { account_id: "acct", label: "Paper account", connection_id: "conn-1", provider_route: "alpaca", environment: "paper", active: false, included: true, trade_enabled: false, version: 3, credential_version: 7, relink_required: true },
  ] });
  api.replaceConnectionCredentials.mockResolvedValue({});
  api.refreshPortfolio.mockResolvedValue({});
  renderSection();
  expect(await screen.findByText(/Relink required/)).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Paper account Paper" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Relink paper account" }));
  const form = screen.getByRole("form", { name: "Replace Alpaca paper keys" });
  fillKeys(form);
  fireEvent.click(screen.getByRole("button", { name: "Replace paper keys" }));
  await waitFor(() => expect(api.replaceConnectionCredentials).toHaveBeenCalledWith("conn-1", 7, { apiKey: KEY, secretKey: SECRET }));
  await waitFor(() => expect(screen.queryByRole("form", { name: "Replace Alpaca paper keys" })).toBeNull());
});

it("cancelling a key replacement clears the inputs without a request", async () => {
  api.getConnections.mockResolvedValue({ configured: {}, options: options({}), accounts: [
    { account_id: "acct", label: "Paper account", connection_id: "conn-1", provider_route: "alpaca", environment: "paper", active: true, included: true, trade_enabled: false, version: 0, credential_version: 1 },
  ] });
  renderSection();
  fireEvent.click(await screen.findByRole("button", { name: "Replace keys" }));
  fillKeys(screen.getByRole("form", { name: "Replace Alpaca paper keys" }));
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("form", { name: "Replace Alpaca paper keys" })).toBeNull();
  expect(api.replaceConnectionCredentials).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Replace keys" }));
  for (const input of screen.getByRole("form", { name: "Replace Alpaca paper keys" }).querySelectorAll("input")) expect(input.value).toBe("");
});

it("lists every connection type with access and setup status, including unavailable ones", async () => {
  api.getConnections.mockResolvedValue({ configured: { snaptrade: false }, options: options({ snaptrade: false }), accounts: [] });
  renderSection();
  await screen.findByRole("form", { name: "Link Alpaca paper account" });
  for (const name of ["Alpaca paper", "Charles Schwab", "Fidelity", "Sample accounts", "Other brokerages", "CSV import"]) expect(screen.getByRole("article", { name })).toBeTruthy();
  const schwab = screen.getByRole("article", { name: "Charles Schwab" });
  expect(schwab.textContent).toContain("Access: Read-only");
  expect(schwab.textContent).toContain("Setup: Needs setup");
  expect(schwab.textContent).toContain("Charles Schwab is not configured on this server.");
  expect(schwab.textContent).toContain("Set up Charles Schwab.");
  expect(schwab.querySelector("button")).toBeNull();
  expect(screen.getByRole("article", { name: "Alpaca paper" }).textContent).toContain("Access: Paper only");
  expect(screen.getByRole("article", { name: "CSV import" }).textContent).toContain("Setup: Planned");
  expect(screen.getByText("No accounts connected yet.")).toBeTruthy();
});

it("authorizes a read-only brokerage through its own portal link", async () => {
  api.getConnections.mockResolvedValue({ configured: { snaptrade: true }, options: options({ snaptrade: true }), accounts: [] });
  api.getSnapTradePortal.mockResolvedValue({ url: "https://portal.example/fidelity" });
  renderSection();
  fireEvent.click(await screen.findByRole("button", { name: "Authorize Fidelity" }));
  await waitFor(() => expect(api.getSnapTradePortal).toHaveBeenCalledWith({ broker: "FIDELITY" }));
  const fidelity = screen.getByRole("article", { name: "Fidelity" });
  await waitFor(() => expect(fidelity.querySelector("a")?.getAttribute("href")).toBe("https://portal.example/fidelity"));
  expect(screen.getByRole("article", { name: "Charles Schwab" }).querySelector("a")).toBeNull();
});

it("keeps real accounts read-only and separate from paper accounts", async () => {
  api.getConnections.mockResolvedValue({ configured: { snaptrade: true }, options: options({ snaptrade: true }), accounts: [
    { account_id: "real", label: "House fund", brokerage: "Schwab", account_number_masked: null, nickname: "House fund", broker_label: "Brokerage account", access: "read_only", last_synced_at: "2026-09-12T20:00:00+00:00", is_stale: true, connection_id: "snaptrade:auth", provider_route: "snaptrade", environment: "live", active: true, included: true, trade_enabled: false, version: 0 },
    { account_id: "paper", label: "Paper account", brokerage: "alpaca", account_number_masked: null, access: "paper", last_synced_at: null, is_stale: false, connection_id: "conn-1", provider_route: "alpaca", environment: "paper", active: true, included: true, trade_enabled: false, version: 0, credential_version: 1 },
  ] });
  api.refreshPortfolio.mockResolvedValue({});
  renderSection();
  const real = await screen.findByRole("group", { name: "Real accounts" });
  const paper = screen.getByRole("group", { name: "Paper accounts" });
  expect(real.textContent).toContain("Brokerage account");
  expect(real.textContent).toContain("House fund");
  expect(real.textContent).toContain("Broker name: Brokerage account");
  expect(real.textContent).toContain("Account number not provided by the broker");
  expect(real.textContent).toContain("Last synced");
  expect(real.textContent).toContain("Showing the last known balance");
  expect(real.textContent).toContain("trading is not available");
  expect(real.textContent).not.toContain("Enable trading");
  expect(paper.textContent).toContain("Not synced yet");
  expect(paper.textContent).toContain("Enable trading");
  fireEvent.click(Array.from(real.querySelectorAll("button")).find((button) => button.textContent === "Refresh")!);
  await waitFor(() => expect(api.refreshPortfolio).toHaveBeenCalledTimes(1));
  api.updateAccountConnection.mockResolvedValue({});
  fireEvent.change(real.querySelector("input[name=nickname]")!, { target: { value: "Retirement" } });
  fireEvent.submit(real.querySelector("form.rename")!);
  await waitFor(() => expect(api.updateAccountConnection).toHaveBeenCalledWith(expect.objectContaining({ account_id: "real" }), { nickname: "Retirement" }));
});

it("explains when the server cannot store paper keys", async () => {
  api.getConnections.mockResolvedValue({ configured: { alpaca_paper: false }, options: options({ alpaca_paper: false }), accounts: [] });
  renderSection();
  expect(await screen.findByText(/Alpaca paper is not configured on this server\./)).toBeTruthy();
  expect(screen.queryByLabelText("API key ID")).toBeNull();
});

it("reports a rejection under StrictMode remounts", async () => {
  api.getConnections.mockResolvedValue({ configured: {}, options: options({}), accounts: [] });
  api.linkAlpacaPaper.mockRejectedValue(new api.ApiError(422, "bad"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<StrictMode><QueryClientProvider client={client}><ConnectionsSection /></QueryClientProvider></StrictMode>);
  const form = await screen.findByRole("form", { name: "Link Alpaca paper account" });
  fillKeys(form);
  fireEvent.click(screen.getByRole("button", { name: "Link paper account" }));
  expect((await screen.findByRole("alert")).textContent).toContain("Alpaca rejected these keys");
  for (const input of form.querySelectorAll("input")) expect(input.disabled).toBe(false);
});

it("lets the owner save SnapTrade keys without echoing them, and hides the form from everyone else", async () => {
  api.getConnections.mockResolvedValue({ configured: { snaptrade: false }, snaptrade_setup: { can_edit: true, saved: false }, options: options({ snaptrade: false }), accounts: [] });
  api.saveSnapTradeSetup.mockRejectedValueOnce(new api.ApiError(422, "SENTINEL-DETAIL"));
  renderSection();
  const form = await screen.findByRole("form", { name: "SnapTrade setup" });
  expect(form.textContent).toContain("no restart");
  const [clientId, consumerKey] = Array.from(form.querySelectorAll("input"));
  expect(clientId.type).toBe("password");
  expect(consumerKey.type).toBe("password");
  const fill = () => {
    fireEvent.change(clientId, { target: { value: " SENTINEL-ID " } });
    fireEvent.change(consumerKey, { target: { value: "SENTINEL-KEY" } });
    fireEvent.click(screen.getByRole("button", { name: "Save SnapTrade keys" }));
  };
  fill();
  expect((await screen.findByRole("alert")).textContent).toContain("SnapTrade did not accept these keys");
  expect(document.body.textContent).not.toContain("SENTINEL");
  expect(clientId.value).toBe("");
  expect(consumerKey.value).toBe("");

  api.saveSnapTradeSetup.mockResolvedValueOnce({ configured: true, saved: true });
  api.getConnections.mockResolvedValue({ configured: { snaptrade: true }, snaptrade_setup: { can_edit: true, saved: true }, options: options({ snaptrade: true }), accounts: [] });
  fill();
  await waitFor(() => expect(api.saveSnapTradeSetup).toHaveBeenLastCalledWith({ clientId: "SENTINEL-ID", consumerKey: "SENTINEL-KEY" }));
  expect(await screen.findByRole("button", { name: "Authorize Charles Schwab" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Replace SnapTrade keys" })).toBeTruthy();
  expect(document.body.textContent).not.toContain("SENTINEL");
  cleanup();

  api.getConnections.mockResolvedValue({ configured: { snaptrade: false }, snaptrade_setup: { can_edit: false, saved: false }, options: options({ snaptrade: false }), accounts: [] });
  renderSection();
  await screen.findByRole("article", { name: "Charles Schwab" });
  expect(screen.queryByRole("form", { name: "SnapTrade setup" })).toBeNull();
});
