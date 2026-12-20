// @vitest-environment jsdom
import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { AccountControl } from "./AccountControl";
import { SignInGate } from "./SignInGate";

const api = vi.hoisted(() => ({
  getOwnerSession: vi.fn(),
  setSessionGuard: vi.fn(),
  signOut: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, ...api };
});

const SIGNED_OUT = { login_required: true, authenticated: false, provider: "google" };

function signedIn(userId: string) {
  return {
    login_required: true,
    authenticated: true,
    provider: "google",
    mode: "google",
    user_id: userId,
  };
}

const privateData = vi.fn();


beforeEach(() => {
  Object.values(api).forEach((mock) => mock.mockReset());
  privateData.mockReset();
  api.getOwnerSession.mockResolvedValue(signedIn("user_a"));
  api.signOut.mockResolvedValue(undefined);
  window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

test("signed-out visitors get a Google sign-in link and no dashboard", async () => {
  api.getOwnerSession.mockResolvedValue(SIGNED_OUT);
  render(<SignInGate>Private portfolio</SignInGate>);
  expect(screen.getByText("Checking sign-in…")).toBeTruthy();
  const link = await screen.findByRole("link", { name: "Sign in with Google" });
  expect(link.getAttribute("href")).toBe("/api/auth/google/start");
  expect(screen.queryByText("Private portfolio")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(api.setSessionGuard).toHaveBeenLastCalledWith(false);
});

test("the signed-in owner sees the dashboard with a sign-out control", async () => {
  render(
    <SignInGate>
      <AccountControl />
      Private portfolio
    </SignInGate>,
  );
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  const button = screen.getByRole("button", { name: "Sign out" });
  expect(button.closest(".rail-account")).toBeTruthy();
  expect(api.setSessionGuard).toHaveBeenLastCalledWith(true);
});

test("local runs open the dashboard without sign-in or a sign-out control", async () => {
  api.getOwnerSession.mockResolvedValue({
    login_required: false,
    authenticated: true,
    provider: null,
    mode: "local",
    user_id: "owner",
  });
  render(
    <SignInGate>
      <AccountControl />
      Private portfolio
    </SignInGate>,
  );
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
  expect(api.setSessionGuard).toHaveBeenLastCalledWith(false);
});

test.each([
  ["not_invited", /has not been invited/, /owns this dashboard/],
  ["awaiting_access", /doesn't have access yet/, /Ask the dashboard owner/],
  ["account_disabled", /has been disabled/, /Ask the dashboard owner/],
  ["owner_binding_missing", /is not bound to it yet/, null],
  ["owner_verified", /confirmed as the owner/, null],
  ["unavailable", /temporarily unavailable/, null],
  ["failed", /did not complete/, null],
  ["something_new", /did not complete/, null],
])("a sign-in refused as %s says why and offers sign-in again", async (code, text, next) => {
  api.getOwnerSession.mockResolvedValue(SIGNED_OUT);
  window.history.replaceState(null, "", `/?sign_in=${code}&tab=overview`);
  render(<SignInGate>Private portfolio</SignInGate>);
  expect((await screen.findByRole("alert")).textContent).toMatch(text);
  if (next) expect(screen.getByText(next)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Sign in with Google" })).toBeTruthy();
  expect(screen.queryByText("Private portfolio")).toBeNull();
  expect(window.location.search).toBe("?tab=overview");
});

test("a refused sign-in is still explained under StrictMode", async () => {
  api.getOwnerSession.mockResolvedValue(SIGNED_OUT);
  window.history.replaceState(null, "", "/?sign_in=not_invited");
  render(
    <StrictMode>
      <SignInGate>Private portfolio</SignInGate>
    </StrictMode>,
  );
  expect((await screen.findByRole("alert")).textContent).toMatch(/has not been invited/);
  await act(async () => {});
  expect(screen.getByRole("alert").textContent).toMatch(/has not been invited/);
  expect(window.location.search).toBe("");
});

test("a closed or failing API explains itself and can be retried", async () => {
  const { ApiError } = await import("../api/client");
  api.getOwnerSession.mockRejectedValue(
    new ApiError(503, "closed", "auth_not_configured"),
  );
  render(<SignInGate>Private portfolio</SignInGate>);
  expect(await screen.findByText(/not configured for this dashboard/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Sign in with Google" })).toBeNull();

  api.getOwnerSession.mockRejectedValue(new Error("network down"));
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText(/unavailable: network down/)).toBeTruthy();

  api.getOwnerSession.mockResolvedValue(signedIn("user_a"));
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
});

test("signing out revokes the session and returns to the gate", async () => {
  privateData.mockResolvedValue("alpha holdings");
  render(
    <SignInGate>
      <AccountControl />
      <PendingWork save={() => new Promise(() => {})} />
    </SignInGate>,
  );
  expect(await screen.findByText("alpha holdings")).toBeTruthy();
  const client = seenClient!;
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(await screen.findByRole("link", { name: "Sign in with Google" })).toBeTruthy();
  expect(api.signOut).toHaveBeenCalledTimes(1);
  expect(api.setSessionGuard).toHaveBeenLastCalledWith(false);
  expect(screen.queryByText("alpha holdings")).toBeNull();
  expect(client.getQueryCache().getAll()).toHaveLength(0);
});

test("a failed sign-out shows what the server still says", async () => {
  api.signOut.mockRejectedValue(new Error("offline"));
  render(
    <SignInGate>
      <AccountControl />
      Private portfolio
    </SignInGate>,
  );
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  expect(api.getOwnerSession).toHaveBeenCalledTimes(2);
});

test("a rejected session unmounts the dashboard", async () => {
  const { SESSION_REJECTED_EVENT } = await import("../api/client");
  render(<SignInGate>Private portfolio</SignInGate>);
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  act(() => {
    window.dispatchEvent(new Event(SESSION_REJECTED_EVENT));
  });
  expect(screen.getByText(/session ended/)).toBeTruthy();
  expect(screen.queryByText("Private portfolio")).toBeNull();
  expect(screen.getByRole("link", { name: "Sign in with Google" })).toBeTruthy();
});

test("the account control renders only inside a signed-in session", () => {
  render(<AccountControl />);
  expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
});

let seenClient: QueryClient | null = null;

function PendingWork({ save }: { save: () => Promise<string> }) {
  seenClient = useQueryClient();
  const query = useQuery({ queryKey: ["private"], queryFn: privateData });
  const mutation = useMutation({ mutationFn: save });
  return (
    <>
      <p>{query.data ?? "loading private"}</p>
      <button type="button" onClick={() => mutation.mutate()}>
        Save
      </button>
      {mutation.isPending && <p>Saving…</p>}
      {mutation.data && <p>{mutation.data}</p>}
    </>
  );
}

test("a rejection mid-session tears down queries, mutations and the guard", async () => {
  const { SESSION_REJECTED_EVENT } = await import("../api/client");
  privateData.mockResolvedValue("alpha holdings");
  render(
    <SignInGate>
      <PendingWork save={() => new Promise(() => {})} />
    </SignInGate>,
  );
  expect(await screen.findByText("alpha holdings")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Saving…")).toBeTruthy();
  const client = seenClient!;
  expect(client.getMutationCache().getAll()).toHaveLength(1);
  api.setSessionGuard.mockClear();

  act(() => {
    window.dispatchEvent(
      new CustomEvent(SESSION_REJECTED_EVENT, { detail: "account_disabled" }),
    );
  });
  expect(screen.getByRole("heading", { name: "Account disabled" })).toBeTruthy();
  expect(screen.getByText(/re-enable it/)).toBeTruthy();
  expect(screen.queryByText("alpha holdings")).toBeNull();
  expect(screen.queryByText("Saving…")).toBeNull();
  expect(api.setSessionGuard).toHaveBeenCalledWith(false);
  expect(client.getQueryCache().find({ queryKey: ["private"] })).toBeUndefined();
  expect(client.getMutationCache().getAll()).toHaveLength(0);
  expect(api.getOwnerSession).toHaveBeenCalledTimes(1);
});

test("a new session never sees pending work from the previous one", async () => {
  privateData.mockResolvedValueOnce("alpha holdings");
  let finishAlpha: (value: string) => void = () => {};
  const save = vi.fn(
    () =>
      new Promise<string>((resolve) => {
        finishAlpha = resolve;
      }),
  );
  render(
    <SignInGate>
      <AccountControl />
      <PendingWork save={save} />
    </SignInGate>,
  );
  expect(await screen.findByText("alpha holdings")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Saving…")).toBeTruthy();
  const alphaClient = seenClient!;

  api.signOut.mockRejectedValue(new Error("offline"));
  api.getOwnerSession.mockResolvedValue(signedIn("user_b"));
  privateData.mockResolvedValueOnce("beta holdings");
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(await screen.findByText("beta holdings")).toBeTruthy();
  expect(alphaClient.getMutationCache().getAll()).toHaveLength(0);
  expect(alphaClient.getQueryCache().getAll()).toHaveLength(0);
  await act(async () => finishAlpha("alpha saved"));
  expect(screen.queryByText("alpha saved")).toBeNull();
  expect(screen.queryByText("Saving…")).toBeNull();
  expect(seenClient).not.toBe(alphaClient);
  expect(save).toHaveBeenCalledTimes(1);
});
