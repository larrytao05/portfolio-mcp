import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { SignIn, UserButton, useAuth } from "@clerk/react";
import { AccountSlot } from "./accountSlot";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import {
  ApiError,
  getOwnerSession,
  SESSION_REJECTED_EVENT,
  setSessionTokenGetter,
} from "../api/client";

const SESSION_KEY = ["clerk-session"];

type AccessState = {
  title: string;
  message: string;
  nextStep?: string;
  retry: boolean;
  retryLabel?: string;
};

const ACCESS_STATES: Record<string, AccessState> = {
  not_invited: {
    title: "Not invited",
    message: "This account has not been invited to the dashboard.",
    nextStep:
      "Ask the dashboard owner for an invite, or sign out and use an invited account.",
    retry: false,
  },
  awaiting_access: {
    title: "Waiting for access",
    message: "You're signed in, but this account doesn't have access yet.",
    nextStep:
      "Ask the dashboard owner to approve this account, then check again. You can close this page; nothing is set up until access is granted.",
    retry: true,
    retryLabel: "Check again",
  },
  account_disabled: {
    title: "Account disabled",
    message: "This account has been disabled.",
    nextStep:
      "Ask the dashboard owner to re-enable it, or sign out and use another account.",
    retry: false,
  },
  admission_not_configured: {
    title: "Sign-in is closed",
    message: "Sign-in to this dashboard is closed while it is being set up.",
    nextStep: "Nothing is wrong with your account. Try again later.",
    retry: true,
  },
  owner_binding_missing: {
    title: "Sign-in is closed",
    message: "Sign-in is not configured for this dashboard yet.",
    retry: true,
  },
  auth_not_configured: {
    title: "Sign-in is closed",
    message: "Sign-in is not configured for this dashboard yet.",
    retry: true,
  },
};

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

export function ClerkGate({ children }: { children: ReactNode }) {
  const { isLoaded, isSignedIn, userId, sessionId, getToken } = useAuth();
  const getTokenRef = useRef(getToken);
  getTokenRef.current = getToken;
  const sessionKey = isLoaded && isSignedIn ? `${userId}:${sessionId}` : null;
  const queryClient = useMemo(() => {
    setSessionTokenGetter(
      sessionKey === null ? null : () => getTokenRef.current(),
    );
    return sessionKey === null ? null : sessionQueryClient();
  }, [sessionKey]);

  useEffect(
    () => () => {
      if (queryClient !== null) discard(queryClient);
    },
    [queryClient],
  );

  if (!isLoaded) {
    return (
      <main className="owner-gate">
        <p className="muted">Checking sign-in…</p>
      </main>
    );
  }
  if (queryClient === null) {
    return (
      <main className="owner-gate">
        <h1>Portfolio Dashboard</h1>
        <SignIn routing="hash" />
      </main>
    );
  }
  return (
    <QueryClientProvider client={queryClient} key={sessionKey}>
      <AdmittedSession>{children}</AdmittedSession>
    </QueryClientProvider>
  );
}

function AdmittedSession({ children }: { children: ReactNode }) {
  const { signOut } = useAuth();
  const queryClient = useQueryClient();
  const [rejected, setRejected] = useState<string | null>(null);
  const session = useQuery({
    queryKey: SESSION_KEY,
    queryFn: getOwnerSession,
    retry: false,
    enabled: rejected === null,
  });

  useEffect(() => {
    const reject = (event: Event) => {
      setSessionTokenGetter(null);
      discard(queryClient);
      const code = event instanceof CustomEvent ? event.detail : undefined;
      setRejected(typeof code === "string" ? code : "invalid_session");
    };
    window.addEventListener(SESSION_REJECTED_EVENT, reject);
    return () => window.removeEventListener(SESSION_REJECTED_EVENT, reject);
  }, [queryClient]);

  const signOutButton = (
    <button type="button" onClick={() => void signOut()}>
      Sign out
    </button>
  );
  const actions = (primary?: ReactNode) => (
    <div className="gate-actions">
      {primary}
      {signOutButton}
    </div>
  );
  if (rejected !== null) {
    return (
      <main className="owner-gate">
        <h1>Portfolio Dashboard</h1>
        <p role="alert">{rejectionMessage(rejected)}</p>
        {actions()}
      </main>
    );
  }
  if (session.isPending) {
    return (
      <main className="owner-gate">
        <p className="muted">Checking sign-in…</p>
      </main>
    );
  }
  if (session.isError) {
    const error = session.error;
    const code = error instanceof ApiError ? error.code : undefined;
    const state = code === undefined ? undefined : ACCESS_STATES[code];
    return (
      <main className="owner-gate">
        <h1>{state?.title ?? "Portfolio Dashboard"}</h1>
        <p role="alert">
          {state?.message ?? `The dashboard is unavailable: ${error.message}`}
        </p>
        {state?.nextStep ? <p className="muted">{state.nextStep}</p> : null}
        {actions(
          state?.retry === false ? null : (
            <button
              type="button"
              className="gate-primary"
              onClick={() => void session.refetch()}
            >
              {state?.retryLabel ?? "Try again"}
            </button>
          ),
        )}
      </main>
    );
  }
  if (!session.data.authenticated) {
    return (
      <main className="owner-gate">
        <h1>Portfolio Dashboard</h1>
        <p role="alert">Your session was not accepted.</p>
        {actions()}
      </main>
    );
  }
  return (
    <AccountSlot.Provider value={<UserButton />}>{children}</AccountSlot.Provider>
  );
}

function rejectionMessage(code: string) {
  if (code === "not_invited") return "This account has not been invited to the dashboard.";
  if (code === "owner_binding_missing") return "Sign-in is not configured for this dashboard yet.";
  return "Your session ended. Sign in again to continue.";
}
