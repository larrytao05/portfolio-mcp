/* eslint-disable react-refresh/only-export-components */
// Stand-in for @clerk/react, aliased in only by the verify launcher's
// --simulated-clerk mode. Production builds never import this file.
import { type ReactNode, useSyncExternalStore } from "react";

type Session = { userId: string; sessionId: string } | null;

const STORAGE_KEY = "simulated-clerk-session";
const listeners = new Set<() => void>();
let current: Session = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? "null");

function setSession(next: Session) {
  current = next;
  if (next === null) sessionStorage.removeItem(STORAGE_KEY);
  else sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function signIn(user: "a" | "b") {
  setSession({ userId: `sim_user_${user}`, sessionId: `sess_${Date.now()}` });
}

export function ClerkProvider({ children }: { publishableKey: string; children: ReactNode }) {
  return <>{children}</>;
}

export function useAuth() {
  const session = useSyncExternalStore(subscribe, () => current);
  return {
    isLoaded: true,
    isSignedIn: session !== null,
    userId: session?.userId ?? null,
    sessionId: session?.sessionId ?? null,
    getToken: async () =>
      current === null ? null : `sim:${current.userId}:${current.sessionId}`,
    signOut: async () => setSession(null),
  };
}

export function SignIn(props: { routing?: string }) {
  void props;
  return (
    <section aria-label="Simulated sign-in">
      <p className="muted">Simulated Clerk (verification only)</p>
      <button type="button" onClick={() => signIn("a")}>
        Sign in as simulated user A
      </button>
      <button type="button" onClick={() => signIn("b")}>
        Sign in as simulated user B
      </button>
    </section>
  );
}

export function UserButton() {
  const session = useSyncExternalStore(subscribe, () => current);
  const user = session?.userId.replace("sim_user_", "").toUpperCase();
  return (
    <button type="button" onClick={() => setSession(null)}>
      Sign out (simulated user {user})
    </button>
  );
}
