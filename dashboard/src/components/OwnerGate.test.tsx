// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { OWNER_LOGIN_REQUIRED_EVENT } from "../api/client";
import { OwnerGate } from "./OwnerGate";

const api = vi.hoisted(() => ({
  getOwnerSession: vi.fn(),
  signInOwner: vi.fn(),
  signOutOwner: vi.fn(),
}));

vi.mock("../api/client", () => ({
  ...api,
  OWNER_LOGIN_REQUIRED_EVENT: "owner-login-required",
}));

function renderGate() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <OwnerGate>
        <p>Private portfolio</p>
      </OwnerGate>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  Object.values(api).forEach((mock) => mock.mockReset());
});
afterEach(cleanup);

test("local runs without owner login show the dashboard and no sign-out", async () => {
  api.getOwnerSession.mockResolvedValue({ login_required: false, authenticated: true });
  renderGate();
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
});

test("signed-out visitors see only the login form until the password is accepted", async () => {
  api.getOwnerSession.mockResolvedValueOnce({ login_required: true, authenticated: false });
  api.signInOwner.mockRejectedValueOnce(new Error("Incorrect password"));
  renderGate();
  const input = await screen.findByLabelText("Owner password");
  expect(screen.queryByText("Private portfolio")).toBeNull();

  fireEvent.change(input, { target: { value: "wrong" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Incorrect password");
  expect(screen.queryByText("Private portfolio")).toBeNull();

  api.signInOwner.mockResolvedValueOnce({ authenticated: true });
  api.getOwnerSession.mockResolvedValue({ login_required: true, authenticated: true });
  fireEvent.change(input, { target: { value: "right" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  expect(api.signInOwner.mock.calls[1][0]).toBe("right");
});

test("an expired session or signing out returns to the login form", async () => {
  api.getOwnerSession.mockResolvedValueOnce({ login_required: true, authenticated: true });
  renderGate();
  await screen.findByText("Private portfolio");

  window.dispatchEvent(new Event(OWNER_LOGIN_REQUIRED_EVENT));
  await screen.findByLabelText("Owner password");
  expect(screen.queryByText("Private portfolio")).toBeNull();
});

test("signing out hides the dashboard", async () => {
  api.getOwnerSession.mockResolvedValueOnce({ login_required: true, authenticated: true });
  api.signOutOwner.mockResolvedValue({ authenticated: false });
  api.getOwnerSession.mockResolvedValue({ login_required: true, authenticated: false });
  renderGate();
  fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  await screen.findByLabelText("Owner password");
  await waitFor(() => expect(screen.queryByText("Private portfolio")).toBeNull());
});

test("a closed API shows the reason instead of the dashboard", async () => {
  api.getOwnerSession.mockRejectedValue(new Error("Owner login is not configured; the API is closed"));
  renderGate();
  expect((await screen.findByRole("alert")).textContent).toContain("not configured");
  expect(screen.queryByText("Private portfolio")).toBeNull();
});
