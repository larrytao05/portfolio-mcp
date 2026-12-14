import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { SignIn, UserButton, useAuth } from "@clerk/react";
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
  signOutOwner,
} from "../api/client";

const SESSION_KEY = ["clerk-session"];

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

  useEffect(() => {
    if (isLoaded && !isSignedIn) void signOutOwner().catch(() => undefined);
  }, [isLoaded, isSignedIn]);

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
  if (rejected !== null) {
    return (
      <main className="owner-gate">
        <h1>Portfolio Dashboard</h1>
        <p role="alert">{rejectionMessage(rejected)}</p>
        {signOutButton}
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
    const message =
      code === "not_invited" || code === "owner_binding_missing"
        ? rejectionMessage(code)
        : code === "auth_not_configured"
          ? rejectionMessage("owner_binding_missing")
          : `The dashboard is unavailable: ${error.message}`;
    return (
      <main className="owner-gate">
        <h1>Portfolio Dashboard</h1>
        <p role="alert">{message}</p>
        {code === "not_invited" ? null : (
          <button type="button" onClick={() => void session.refetch()}>
            Try again
          </button>
        )}
        {signOutButton}
      </main>
    );
  }
  if (!session.data.authenticated) {
    return (
      <main className="owner-gate">
        <h1>Portfolio Dashboard</h1>
        <p role="alert">Your session was not accepted.</p>
        {signOutButton}
      </main>
    );
  }
  return (
    <>
      <div className="sign-out">
        <UserButton />
      </div>
      {children}
    </>
  );
}

function rejectionMessage(code: string) {
  if (code === "not_invited") return "This account has not been invited to the dashboard.";
  if (code === "owner_binding_missing") return "Sign-in is not configured for this dashboard yet.";
  return "Your session ended. Sign in again to continue.";
}
