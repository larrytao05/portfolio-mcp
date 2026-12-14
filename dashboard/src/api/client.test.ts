import { afterEach, expect, test, vi } from "vitest";

import {
  getJson,
  SESSION_REJECTED_EVENT,
  setSessionTokenGetter,
} from "./client";

afterEach(() => {
  setSessionTokenGetter(null);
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

test("requests carry no Authorization header without a session", async () => {
  const fetchMock = stubFetch();
  await getJson("/api/health");
  expect(
    new Headers(fetchMock.mock.calls[0][1].headers).has("Authorization"),
  ).toBe(false);
});

test("same-origin requests attach a fresh session token per call", async () => {
  const fetchMock = stubFetch();
  const getter = vi
    .fn()
    .mockResolvedValueOnce("first")
    .mockResolvedValueOnce("second");
  setSessionTokenGetter(getter);
  await getJson("/api/overview", {
    headers: { "Content-Type": "application/json" },
  });
  await getJson("/api/overview");
  const headers = fetchMock.mock.calls.map(
    ([, init]) => new Headers(init.headers),
  );
  expect(headers[0].get("Authorization")).toBe("Bearer first");
  expect(headers[0].get("Content-Type")).toBe("application/json");
  expect(headers[1].get("Authorization")).toBe("Bearer second");
});

test("a missing token fails without calling the API", async () => {
  const fetchMock = stubFetch();
  setSessionTokenGetter(() => Promise.resolve(null));
  await expect(getJson("/api/overview")).rejects.toMatchObject({
    status: 401,
    code: "invalid_session",
  });
  expect(fetchMock).not.toHaveBeenCalled();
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
  setSessionTokenGetter(() => Promise.resolve("old"));
  const pending = getJson("/api/overview");
  await Promise.resolve();
  await Promise.resolve();
  setSessionTokenGetter(() => Promise.resolve("new"));
  resolve(
    new Response(JSON.stringify({ secret: "old user" }), { status: 401 }),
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

test("tokens go only to same-origin API paths", async () => {
  const fetchMock = stubFetch();
  const getter = vi.fn().mockResolvedValue("secret");
  setSessionTokenGetter(getter);
  for (const path of [
    "//evil.example/api/overview",
    "https://evil.example/api/overview",
    "/assets/app.js",
    "/apiary",
  ]) {
    await getJson(path);
  }
  for (const [, init] of fetchMock.mock.calls) {
    expect(new Headers(init.headers).has("Authorization")).toBe(false);
  }
  expect(getter).not.toHaveBeenCalled();
});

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
  setSessionTokenGetter(() => Promise.resolve("a"));
  const pending = getJson("/api/refresh", { method: "POST" });
  await vi.waitFor(() => expect(signals).toHaveLength(1));
  setSessionTokenGetter(null);
  expect(signals[0].aborted).toBe(true);
  await expect(pending).rejects.toMatchObject({ code: "stale_session" });
});

test("the caller's own abort signal still applies", async () => {
  const fetchMock = stubFetch();
  setSessionTokenGetter(() => Promise.resolve("a"));
  const controller = new AbortController();
  await getJson("/api/overview", { signal: controller.signal });
  const signal = fetchMock.mock.calls[0][1].signal as AbortSignal;
  expect(signal.aborted).toBe(false);
  controller.abort();
  expect(signal.aborted).toBe(true);
});

test("disabled, uninvited and rejected sessions end the Clerk session", async () => {
  const seen = rejections();
  setSessionTokenGetter(() => Promise.resolve("a"));
  for (const [status, code] of [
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
    "not_invited",
    "account_disabled",
    "invalid_session",
    "owner_binding_missing",
  ]);
});

test("an absent token ends the session", async () => {
  const seen = rejections();
  stubFetch();
  setSessionTokenGetter(() => Promise.resolve(null));
  await expect(getJson("/api/overview")).rejects.toMatchObject({
    code: "invalid_session",
  });
  seen.stop();
  expect(seen.codes).toEqual(["invalid_session"]);
});

test("legacy sessions do not raise Clerk rejections", async () => {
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
  setSessionTokenGetter(() => Promise.resolve("a"));
  const pending = getJson("/api/overview");
  await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
  setSessionTokenGetter(() => Promise.resolve("b"));
  resolve(errorResponse(401, "invalid_session"));
  await expect(pending).rejects.toMatchObject({ code: "stale_session" });
  seen.stop();
  expect(seen.codes).toEqual([]);
});

test("a refused session check is left to the sign-in gate", async () => {
  const seen = rejections();
  setSessionTokenGetter(() => Promise.resolve("a"));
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
