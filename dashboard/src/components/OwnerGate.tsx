import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  getOwnerSession,
  OWNER_LOGIN_REQUIRED_EVENT,
  signInOwner,
  signOutOwner,
} from "../api/client";

const SESSION_KEY = ["owner-session"];

export function OwnerGate({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [password, setPassword] = useState("");
  const session = useQuery({
    queryKey: SESSION_KEY,
    queryFn: getOwnerSession,
    retry: false,
  });
  const signIn = useMutation({
    mutationFn: signInOwner,
    onSuccess: () => {
      setPassword("");
      return queryClient.invalidateQueries({ queryKey: SESSION_KEY });
    },
  });
  const signOut = useMutation({
    mutationFn: signOutOwner,
    onSettled: () => {
      queryClient.clear();
    },
  });

  useEffect(() => {
    const expire = () => {
      queryClient.setQueryData(SESSION_KEY, {
        login_required: true,
        authenticated: false,
      });
    };
    window.addEventListener(OWNER_LOGIN_REQUIRED_EVENT, expire);
    return () => window.removeEventListener(OWNER_LOGIN_REQUIRED_EVENT, expire);
  }, [queryClient]);

  if (session.isPending) {
    return (
      <main className="owner-gate">
        <p className="muted">Checking sign-in…</p>
      </main>
    );
  }
  if (session.isError) {
    return (
      <main className="owner-gate">
        <h1>Portfolio Dashboard</h1>
        <p role="alert">
          The dashboard is unavailable: {session.error.message}
        </p>
        <button type="button" onClick={() => session.refetch()}>
          Try again
        </button>
      </main>
    );
  }
  if (!session.data.authenticated) {
    const submit = (event: FormEvent) => {
      event.preventDefault();
      signIn.mutate(password);
    };
    return (
      <main className="owner-gate">
        <h1>Portfolio Dashboard</h1>
        <form onSubmit={submit}>
          <label htmlFor="owner-password">Owner password</label>
          <input
            id="owner-password"
            type="password"
            autoComplete="current-password"
            autoFocus
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
          <button type="submit" disabled={signIn.isPending}>
            {signIn.isPending ? "Signing in…" : "Sign in"}
          </button>
          {signIn.isError ? <p role="alert">{signIn.error.message}</p> : null}
        </form>
      </main>
    );
  }
  return (
    <>
      {session.data.login_required ? (
        <button
          type="button"
          className="sign-out"
          disabled={signOut.isPending}
          onClick={() => signOut.mutate()}
        >
          Sign out
        </button>
      ) : null}
      {children}
    </>
  );
}
