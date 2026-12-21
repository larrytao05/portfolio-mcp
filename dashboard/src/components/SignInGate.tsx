import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import {
  ApiError,
  getOwnerSession,
  type OwnerSession,
  SESSION_REJECTED_EVENT,
  setSessionGuard,
  SIGN_IN_PATH,
  signOut,
} from "../api/client";
import { AccountSlot } from "./accountSlot";

type AccessState = {
  title: string;
  message: string;
  nextStep?: string;
  retry: boolean;
  retryLabel?: string;
};

const CLOSED: AccessState = {
  title: "Sign-in is closed",
  message: "Sign-in is not configured for this dashboard yet.",
  retry: true,
};

const ACCESS_STATES: Record<string, AccessState> = {
  not_invited: {
    title: "Not invited",
    message: "This Google account has not been invited to the dashboard.",
    nextStep: "Sign in with the Google account that owns this dashboard.",
    retry: false,
  },
  awaiting_access: {
    title: "Waiting for access",
    message: "This Google account doesn't have access yet.",
    nextStep:
      "Ask the dashboard owner to approve this account, then sign in again. Nothing is set up until access is granted.",
    retry: false,
  },
  account_disabled: {
    title: "Account disabled",
    message: "This account has been disabled.",
    nextStep:
      "Ask the dashboard owner to re-enable it, or sign in with another account.",
    retry: false,
  },
  admission_not_configured: {
    title: "Sign-in is closed",
    message: "Sign-in to this dashboard is closed while it is being set up.",
    nextStep: "Nothing is wrong with your account. Try again later.",
    retry: true,
  },
  owner_binding_missing: {
    title: "Owner not bound yet",
    message:
      "This is the owner's Google account, but the dashboard is not bound to it yet.",
    retry: false,
  },
  owner_verified: {
    title: "Owner verified",
    message:
      "This Google account is confirmed as the owner. The dashboard opens once its database upgrade finishes.",
    retry: false,
  },
  auth_not_configured: CLOSED,
  unavailable: {
    title: "Portfolio Dashboard",
    message: "Google sign-in is temporarily unavailable. Try again shortly.",
    retry: false,
  },
  failed: {
    title: "Portfolio Dashboard",
    message: "Sign-in did not complete. Try again.",
    retry: false,
  },
  invalid_session: {
    title: "Portfolio Dashboard",
    message: "Your session ended. Sign in again to continue.",
    retry: false,
  },
  sign_in_required: {
    title: "Portfolio Dashboard",
    message: "Your session ended. Sign in again to continue.",
    retry: false,
  },
};

type Gate =
  | { status: "checking" }
  | { status: "open"; session: OwnerSession }
  | { status: "signed_out"; reason: string | null }
  | { status: "unavailable"; reason: string | null; message: string };

function discard(queryClient: QueryClient) {
  void queryClient.cancelQueries();
  queryClient.getMutationCache().clear();
  queryClient.clear();
}

function sessionQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: (failures, error) =>
          !(error instanceof ApiError && error.status > 0 && error.status < 500) &&
          failures < 2,
      },
      mutations: { retry: false },
    },
  });
}

// The callback returns here with ?sign_in=<reason> when it refuses an account.
function signInOutcome(): string | null {
  return new URL(window.location.href).searchParams.get("sign_in");
}

function clearSignInOutcome() {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("sign_in")) return;
  url.searchParams.delete("sign_in");
  window.history.replaceState(null, "", url);
}

export function SignInGate({ children }: { children: ReactNode }) {
  const [gate, setGate] = useState<Gate>({ status: "checking" });
  // Read once during render so a repeated effect still sees the outcome.
  const [outcome] = useState(signInOutcome);

  const check = useCallback(async (reason: string | null) => {
    setGate({ status: "checking" });
    try {
      const session = await getOwnerSession();
      const open = session.authenticated || !session.login_required;
      setSessionGuard(session.login_required && session.authenticated);
      setGate(open ? { status: "open", session } : { status: "signed_out", reason });
    } catch (error) {
      if (error instanceof ApiError && error.code === "stale_session") return;
      setSessionGuard(false);
      setGate({
        status: "unavailable",
        reason: error instanceof ApiError ? (error.code ?? null) : null,
        message: error instanceof Error ? error.message : "Request failed",
      });
    }
  }, []);

  useEffect(() => {
    clearSignInOutcome();
    void check(outcome);
  }, [check, outcome]);

  useEffect(() => {
    const reject = (event: Event) => {
      const code = event instanceof CustomEvent ? event.detail : undefined;
      setSessionGuard(false);
      setGate({
        status: "signed_out",
        reason: typeof code === "string" ? code : "invalid_session",
      });
    };
    window.addEventListener(SESSION_REJECTED_EVENT, reject);
    return () => window.removeEventListener(SESSION_REJECTED_EVENT, reject);
  }, []);

  const sessionKey =
    gate.status === "open" ? (gate.session.user_id ?? "local") : null;
  const queryClient = useMemo(
    () => (sessionKey === null ? null : sessionQueryClient()),
    [sessionKey],
  );
  useEffect(
    () => () => {
      if (queryClient !== null) discard(queryClient);
    },
    [queryClient],
  );

  if (gate.status === "checking") {
    return (
      <main className="owner-gate">
        <p className="muted">Checking sign-in…</p>
      </main>
    );
  }
  if (gate.status === "unavailable") {
    const state = gate.reason === null ? undefined : ACCESS_STATES[gate.reason];
    return (
      <main className="owner-gate">
        <h1>{state?.title ?? "Portfolio Dashboard"}</h1>
        <p role="alert">
          {state?.message ?? `The dashboard is unavailable: ${gate.message}`}
        </p>
        {state?.nextStep ? <p className="muted">{state.nextStep}</p> : null}
        <div className="gate-actions">
          <button
            type="button"
            className="gate-primary"
            onClick={() => void check(null)}
          >
            Try again
          </button>
        </div>
      </main>
    );
  }
  if (gate.status === "signed_out" || queryClient === null) {
    const reason = gate.status === "signed_out" ? gate.reason : null;
    const state = reason === null ? undefined : ACCESS_STATES[reason];
    return (
      <main className="owner-gate">
        <h1>{state?.title ?? "Portfolio Dashboard"}</h1>
        {reason === null ? null : (
          <p role="alert">{state?.message ?? ACCESS_STATES.failed.message}</p>
        )}
        {state?.nextStep ? <p className="muted">{state.nextStep}</p> : null}
        <div className="gate-actions">
          <a className="gate-primary" href={SIGN_IN_PATH}>
            Sign in with Google
          </a>
          {state?.retry ? (
            <button type="button" onClick={() => void check(null)}>
              {state.retryLabel ?? "Try again"}
            </button>
          ) : null}
        </div>
      </main>
    );
  }

  const leave = async () => {
    setSessionGuard(false);
    setGate({ status: "checking" });
    try {
      await signOut();
      setGate({ status: "signed_out", reason: null });
    } catch {
      // The session may still be live; show what the server says.
      await check(null);
    }
  };
  const account = gate.session.login_required ? (
    <button type="button" className="sign-out" onClick={() => void leave()}>
      Sign out
    </button>
  ) : null;
  return (
    <QueryClientProvider client={queryClient} key={sessionKey}>
      <AccountSlot.Provider value={account}>{children}</AccountSlot.Provider>
    </QueryClientProvider>
  );
}
