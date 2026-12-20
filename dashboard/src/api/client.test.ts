import { afterEach, expect, test, vi } from "vitest";

import {
  getJson,
  SESSION_REJECTED_EVENT,
  setSessionGuard,
  signOut,
} from "./client";

afterEach(() => {
  setSessionGuard(false);
  vi.unstubAllGlobals();
});

function stubFetch(body: unknown = { ok: true }) {
  const fetchMock = vi
    .fn()
    .mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify(body), { status: 200 })),
    );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

test("the session travels as a same-origin cookie, never a header", async () => {
  const fetchMock = stubFetch();
  setSessionGuard(true);
  await getJson("/api/overview", {
    headers: { "Content-Type": "application/json" },
  });
  const init = fetchMock.mock.calls[0][1];
  const headers = new Headers(init.headers);
  expect(init.credentials).toBe("same-origin");
  expect(headers.has("Authorization")).toBe(false);
  expect(headers.get("Content-Type")).toBe("application/json");
});

test("signing out posts to the server and reports a failure", async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", fetchMock);
  await signOut();
  expect(fetchMock).toHaveBeenCalledWith("/api/auth/logout", {
    method: "POST",
    credentials: "same-origin",
  });
  fetchMock.mockResolvedValue(new Response(null, { status: 403 }));
  await expect(signOut()).rejects.toMatchObject({ status: 403 });
});

test("responses that land after a session change are discarded", async () => {
  let resolve: (response: Response) => void = () => {};
  vi.stubGlobal(
    "fetch",
    vi.fn().mockReturnValue(
      new Promise<Response>((done) => {
        resolve = done;
      }),
    ),
  );
  setSessionGuard(true);
  const pending = getJson("/api/overview");
  await Promise.resolve();
  setSessionGuard(false);
  resolve(
    new Response(JSON.stringify({ secret: "old user" }), { status: 200 }),
  );
  await expect(pending).rejects.toMatchObject({ code: "stale_session" });
});

function rejections() {
  const codes: string[] = [];
  const listener = (event: Event) =>
    codes.push((event as CustomEvent<string>).detail);
  window.addEventListener(SESSION_REJECTED_EVENT, listener);
  return {
    codes,
    stop: () => window.removeEventListener(SESSION_REJECTED_EVENT, listener),
  };
}

function errorResponse(status: number, code: string) {
  return new Response(JSON.stringify({ error: { code, message: code } }), {
    status,
  });
}

test("a session change aborts in-flight requests", async () => {
  const signals: AbortSignal[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((_path: string, init: RequestInit) => {
      signals.push(init.signal as AbortSignal);
      return new Promise<Response>((_resolve, reject) => {
        init.signal?.addEventListener("abort", () =>
          reject(new DOMException("Aborted", "AbortError")),
        );
      });
    }),
  );
  setSessionGuard(true);
  const pending = getJson("/api/refresh", { method: "POST" });
  await vi.waitFor(() => expect(signals).toHaveLength(1));
  setSessionGuard(false);
  expect(signals[0].aborted).toBe(true);
  await expect(pending).rejects.toMatchObject({ code: "stale_session" });
});

test("the caller's own abort signal still applies", async () => {
  const fetchMock = stubFetch();
  setSessionGuard(true);
  const controller = new AbortController();
  await getJson("/api/overview", { signal: controller.signal });
  const signal = fetchMock.mock.calls[0][1].signal as AbortSignal;
  expect(signal.aborted).toBe(false);
  controller.abort();
  expect(signal.aborted).toBe(true);
});

test("expired, disabled, uninvited and rejected sessions end the session", async () => {
  const seen = rejections();
  setSessionGuard(true);
  for (const [status, code] of [
    [401, "sign_in_required"],
    [403, "not_invited"],
    [403, "account_disabled"],
    [401, "invalid_session"],
    [503, "owner_binding_missing"],
    [500, "internal_error"],
  ] as const) {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(errorResponse(status, code)),
    );
    await expect(getJson("/api/overview")).rejects.toMatchObject({
      status,
      code,
    });
  }
  seen.stop();
  expect(seen.codes).toEqual([
    "sign_in_required",
    "not_invited",
    "account_disabled",
    "invalid_session",
    "owner_binding_missing",
  ]);
});

test("local runs without sign-in raise no rejections", async () => {
  const seen = rejections();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(errorResponse(403, "not_invited")),
  );
  await expect(getJson("/api/overview")).rejects.toMatchObject({ status: 403 });
  seen.stop();
  expect(seen.codes).toEqual([]);
});

test("a delayed error from the previous session is ignored", async () => {
  const seen = rejections();
  let resolve: (response: Response) => void = () => {};
  vi.stubGlobal(
    "fetch",
    vi.fn().mockReturnValue(
      new Promise<Response>((done) => {
        resolve = done;
      }),
    ),
  );
  setSessionGuard(true);
  const pending = getJson("/api/overview");
  await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
  setSessionGuard(false);
  resolve(errorResponse(401, "invalid_session"));
  await expect(pending).rejects.toMatchObject({ code: "stale_session" });
  seen.stop();
  expect(seen.codes).toEqual([]);
});

test("a refused session check is left to the sign-in gate", async () => {
  const seen = rejections();
  setSessionGuard(true);
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(errorResponse(403, "awaiting_access")),
  );
  await expect(getJson("/api/auth/session")).rejects.toMatchObject({
    code: "awaiting_access",
  });
  seen.stop();
  expect(seen.codes).toEqual([]);
});
