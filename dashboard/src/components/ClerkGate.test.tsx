// @vitest-environment jsdom
import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ClerkGate } from "./ClerkGate";
import { AccountControl } from "./AccountControl";

type AuthState = {
  isLoaded: boolean;
  isSignedIn: boolean;
  userId: string | null;
  sessionId: string | null;
  getToken: () => Promise<string | null>;
  signOut: () => Promise<void>;
};

const clerk = vi.hoisted(() => ({
  auth: {} as AuthState,
}));

const api = vi.hoisted(() => ({
  getOwnerSession: vi.fn(),
  setSessionTokenGetter: vi.fn(),
}));

vi.mock("@clerk/react", () => ({
  useAuth: () => clerk.auth,
  SignIn: () => <p>Clerk sign-in</p>,
  UserButton: () => <p>User menu</p>,
}));

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, ...api };
});

function signedIn(userId: string, sessionId: string): AuthState {
  return {
    isLoaded: true,
    isSignedIn: true,
    userId,
    sessionId,
    getToken: vi.fn().mockResolvedValue(`token-${sessionId}`),
    signOut: vi.fn().mockResolvedValue(undefined),
  };
}

const privateData = vi.fn();

function Private() {
  const query = useQuery({ queryKey: ["private"], queryFn: privateData });
  return <p>{query.data ?? "loading private"}</p>;
}

beforeEach(() => {
  Object.values(api).forEach((mock) => mock.mockReset());
  privateData.mockReset();
  api.getOwnerSession.mockResolvedValue({
    login_required: true,
    authenticated: true,
    mode: "clerk",
  });
});
afterEach(cleanup);

test("waits for Clerk and shows sign-in when signed out", () => {
  clerk.auth = { ...signedIn("u", "s"), isLoaded: false, isSignedIn: false };
  const view = render(<ClerkGate>Private portfolio</ClerkGate>);
  expect(screen.getByText("Checking sign-in…")).toBeTruthy();
  expect(api.getOwnerSession).not.toHaveBeenCalled();

  clerk.auth = { ...clerk.auth, isLoaded: true };
  view.rerender(<ClerkGate>Private portfolio</ClerkGate>);
  expect(screen.getByText("Clerk sign-in")).toBeTruthy();
  expect(api.setSessionTokenGetter).toHaveBeenLastCalledWith(null);
});

test("admitted sessions see the dashboard with a session-bound token", async () => {
  clerk.auth = signedIn("user_a", "sess_1");
  render(
    <ClerkGate>
      <AccountControl />
      Private portfolio
    </ClerkGate>,
  );
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  expect(screen.getByText("User menu").closest(".rail-account")).toBeTruthy();
  const getter = api.setSessionTokenGetter.mock.lastCall?.[0];
  await expect(getter()).resolves.toBe("token-sess_1");
});

test("uninvited accounts are refused with a sign-out", async () => {
  const { ApiError } = await import("../api/client");
  api.getOwnerSession.mockRejectedValue(
    new ApiError(403, "This account has not been invited", "not_invited"),
  );
  clerk.auth = signedIn("user_x", "sess_x");
  render(<ClerkGate>Private portfolio</ClerkGate>);
  expect(await screen.findByText(/has not been invited/)).toBeTruthy();
  expect(screen.queryByText("Private portfolio")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(clerk.auth.signOut).toHaveBeenCalled();
});

test.each([
  ["awaiting_access", 403, /doesn't have access yet/, "Check again"],
  ["admission_not_configured", 503, /Sign-in to this dashboard is closed/, "Try again"],
  ["account_disabled", 403, /has been disabled/, null],
])("%s explains the next step and keeps sign-out", async (code, status, text, retry) => {
  const { ApiError } = await import("../api/client");
  api.getOwnerSession.mockRejectedValue(new ApiError(status, "refused", code));
  clerk.auth = signedIn("user_x", "sess_x");
  render(<ClerkGate>Private portfolio</ClerkGate>);
  expect(await screen.findByText(text)).toBeTruthy();
  expect(screen.getByText(/Ask the dashboard owner|Try again later/)).toBeTruthy();
  expect(screen.queryByText("Private portfolio")).toBeNull();
  expect(screen.queryByRole("button", { name: /Try again|Check again/ })?.textContent ?? null).toBe(retry);
  if (retry) {
    api.getOwnerSession.mockResolvedValue({ login_required: true, authenticated: true, mode: "clerk" });
    fireEvent.click(screen.getByRole("button", { name: retry }));
    expect(await screen.findByText("Private portfolio")).toBeTruthy();
    return;
  }
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(clerk.auth.signOut).toHaveBeenCalled();
});

test("switching users discards the previous session's cached data", async () => {
  privateData.mockResolvedValueOnce("alpha holdings");
  clerk.auth = signedIn("user_a", "sess_1");
  const view = render(
    <ClerkGate>
      <Private />
    </ClerkGate>,
  );
  expect(await screen.findByText("alpha holdings")).toBeTruthy();

  let resolveBeta: (value: string) => void = () => {};
  privateData.mockReturnValueOnce(
    new Promise<string>((resolve) => {
      resolveBeta = resolve;
    }),
  );
  clerk.auth = signedIn("user_b", "sess_2");
  view.rerender(
    <ClerkGate>
      <Private />
    </ClerkGate>,
  );
  expect(await screen.findByText("loading private")).toBeTruthy();
  expect(screen.queryByText("alpha holdings")).toBeNull();
  await act(async () => resolveBeta("beta holdings"));
  expect(await screen.findByText("beta holdings")).toBeTruthy();
});

test("a rejected session unmounts the dashboard", async () => {
  const { SESSION_REJECTED_EVENT } = await import("../api/client");
  clerk.auth = signedIn("user_a", "sess_1");
  render(<ClerkGate>Private portfolio</ClerkGate>);
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  act(() => {
    window.dispatchEvent(new Event(SESSION_REJECTED_EVENT));
  });
  expect(screen.getByText(/session ended/)).toBeTruthy();
  expect(screen.queryByText("Private portfolio")).toBeNull();
});

test("the account control renders only inside an admitted session", () => {
  render(<AccountControl />);
  expect(screen.queryByText("User menu")).toBeNull();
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

test("a rejection mid-session tears down queries, mutations and the token", async () => {
  const { SESSION_REJECTED_EVENT } = await import("../api/client");
  privateData.mockResolvedValue("alpha holdings");
  clerk.auth = signedIn("user_a", "sess_1");
  render(
    <ClerkGate>
      <PendingWork save={() => new Promise(() => {})} />
    </ClerkGate>,
  );
  expect(await screen.findByText("alpha holdings")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Saving…")).toBeTruthy();
  const client = seenClient!;
  expect(client.getMutationCache().getAll()).toHaveLength(1);
  api.setSessionTokenGetter.mockClear();

  act(() => {
    window.dispatchEvent(
      new CustomEvent(SESSION_REJECTED_EVENT, { detail: "not_invited" }),
    );
  });
  expect(screen.getByText(/has not been invited/)).toBeTruthy();
  expect(screen.queryByText("alpha holdings")).toBeNull();
  expect(screen.queryByText("Saving…")).toBeNull();
  expect(api.setSessionTokenGetter).toHaveBeenCalledWith(null);
  expect(client.getQueryCache().find({ queryKey: ["private"] })).toBeUndefined();
  expect(client.getMutationCache().getAll()).toHaveLength(0);
  expect(api.getOwnerSession).toHaveBeenCalledTimes(1);
});

test("sign-out and a new user discard pending work from the previous session", async () => {
  privateData.mockResolvedValueOnce("alpha holdings");
  let finishAlpha: (value: string) => void = () => {};
  const save = vi.fn(
    () =>
      new Promise<string>((resolve) => {
        finishAlpha = resolve;
      }),
  );
  clerk.auth = signedIn("user_a", "sess_1");
  const view = render(
    <ClerkGate>
      <PendingWork save={save} />
    </ClerkGate>,
  );
  expect(await screen.findByText("alpha holdings")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Saving…")).toBeTruthy();
  const alphaClient = seenClient!;

  clerk.auth = { ...clerk.auth, isSignedIn: false, userId: null, sessionId: null };
  view.rerender(
    <ClerkGate>
      <PendingWork save={save} />
    </ClerkGate>,
  );
  expect(screen.getByText("Clerk sign-in")).toBeTruthy();
  expect(alphaClient.getMutationCache().getAll()).toHaveLength(0);
  expect(alphaClient.getQueryCache().getAll()).toHaveLength(0);

  privateData.mockResolvedValueOnce("beta holdings");
  clerk.auth = signedIn("user_b", "sess_2");
  view.rerender(
    <ClerkGate>
      <PendingWork save={save} />
    </ClerkGate>,
  );
  expect(await screen.findByText("beta holdings")).toBeTruthy();
  await act(async () => finishAlpha("alpha saved"));
  expect(screen.queryByText("alpha saved")).toBeNull();
  expect(screen.queryByText("Saving…")).toBeNull();
  expect(seenClient).not.toBe(alphaClient);
  expect(save).toHaveBeenCalledTimes(1);
});

test("a mid-session rejection names the access state and its next step", async () => {
  const { SESSION_REJECTED_EVENT } = await import("../api/client");
  clerk.auth = signedIn("user_a", "sess_1");
  render(<ClerkGate>Private portfolio</ClerkGate>);
  expect(await screen.findByText("Private portfolio")).toBeTruthy();
  act(() => {
    window.dispatchEvent(
      new CustomEvent(SESSION_REJECTED_EVENT, { detail: "account_disabled" }),
    );
  });
  expect(screen.getByRole("heading", { name: "Account disabled" })).toBeTruthy();
  expect(screen.getByText(/re-enable it/)).toBeTruthy();
  expect(screen.queryByText("Private portfolio")).toBeNull();
  expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
});
