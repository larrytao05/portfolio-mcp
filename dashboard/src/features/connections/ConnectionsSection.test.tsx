import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import { ConnectionsSection } from "./ConnectionsSection";

const api = vi.hoisted(() => ({
  getConnections: vi.fn(), connectProvider: vi.fn(), disconnectProvider: vi.fn(),
  getSnapTradePortal: vi.fn(), reactivateConnection: vi.fn(), refreshPortfolio: vi.fn(), updateAccountConnection: vi.fn(),
  linkAlpacaPaper: vi.fn(), replaceConnectionCredentials: vi.fn(),
  ApiError: class ApiError extends Error { constructor(public status: number, message: string) { super(message); } },
}));
vi.mock("../../api/client", () => api);
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it("requires an explicit verification action to restore a disconnected SnapTrade connection", async () => {
  api.getConnections.mockResolvedValue({ configured: { snaptrade: true }, accounts: [{ account_id: "fictional", label: "Fixture account", connection_id: "snaptrade:auth", provider_route: "snaptrade", active: false, included: true, trade_enabled: false, version: 1 }] });
  api.reactivateConnection.mockResolvedValue({ status: "connected" });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ConnectionsSection /></QueryClientProvider>);
  expect(await screen.findByText("Fixture account")).toBeTruthy();
  expect(api.reactivateConnection).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Verify and restore connection" }));
  await waitFor(() => expect(api.reactivateConnection.mock.calls[0]?.[0]).toBe("snaptrade:auth"));
});

it("shows affected accounts and requires confirmation before disconnect", async () => {
  api.getConnections.mockResolvedValue({ configured: { fixture: true }, accounts: [
    { account_id: "one", label: "First account", connection_id: "fixture", provider_route: "fixture", active: true, included: true, trade_enabled: false, version: 0 },
    { account_id: "two", label: "Second account", connection_id: "fixture", provider_route: "fixture", active: true, included: true, trade_enabled: false, version: 0 },
  ] });
  api.disconnectProvider.mockResolvedValue({});
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ConnectionsSection /></QueryClientProvider>);
  const buttons = await screen.findAllByRole("button", { name: "Disconnect provider" });
  fireEvent.click(buttons[0]);
  expect(screen.getByRole("group", { name: "Confirm disconnect" }).textContent).toContain("First account");
  expect(screen.getByRole("group", { name: "Confirm disconnect" }).textContent).toContain("Second account");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(api.disconnectProvider).not.toHaveBeenCalled();
  fireEvent.click(buttons[0]);
  fireEvent.click(screen.getByRole("button", { name: "Confirm disconnect" }));
  await waitFor(() => expect(api.disconnectProvider.mock.calls[0]?.[0]).toBe("fixture"));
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
  api.getConnections.mockResolvedValue({ configured: {}, accounts: [] });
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
  api.getConnections.mockResolvedValue({ configured: {}, accounts: [] });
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
  api.getConnections.mockResolvedValue({ configured: {}, accounts: [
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
  api.getConnections.mockResolvedValue({ configured: {}, accounts: [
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

it("hides SnapTrade actions when the server does not offer them", async () => {
  api.getConnections.mockResolvedValue({ configured: { snaptrade: false }, accounts: [] });
  renderSection();
  await screen.findByRole("form", { name: "Link Alpaca paper account" });
  expect(screen.queryByRole("button", { name: "Open connection portal" })).toBeNull();
});

it("explains when the server cannot store paper keys", async () => {
  api.getConnections.mockResolvedValue({ configured: { alpaca_paper: false }, accounts: [] });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ConnectionsSection /></QueryClientProvider>);
  expect(await screen.findByText("Account linking is not configured on this server.")).toBeTruthy();
  expect(screen.queryByLabelText("API key ID")).toBeNull();
});

it("reports a rejection under StrictMode remounts", async () => {
  api.getConnections.mockResolvedValue({ configured: {}, accounts: [] });
  api.linkAlpacaPaper.mockRejectedValue(new api.ApiError(422, "bad"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<StrictMode><QueryClientProvider client={client}><ConnectionsSection /></QueryClientProvider></StrictMode>);
  const form = await screen.findByRole("form", { name: "Link Alpaca paper account" });
  fillKeys(form);
  fireEvent.click(screen.getByRole("button", { name: "Link paper account" }));
  expect((await screen.findByRole("alert")).textContent).toContain("Alpaca rejected these keys");
  for (const input of form.querySelectorAll("input")) expect(input.disabled).toBe(false);
});
