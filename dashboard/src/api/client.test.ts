import { afterEach, expect, test, vi } from "vitest";

import { getJson, setSessionTokenGetter } from "./client";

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
  expect(new Headers(fetchMock.mock.calls[0][1].headers).has("Authorization")).toBe(
    false,
  );
});

test("same-origin requests attach a fresh session token per call", async () => {
  const fetchMock = stubFetch();
  const getter = vi
    .fn()
    .mockResolvedValueOnce("first")
    .mockResolvedValueOnce("second");
  setSessionTokenGetter(getter);
  await getJson("/api/overview", { headers: { "Content-Type": "application/json" } });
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
  resolve(new Response(JSON.stringify({ secret: "old user" }), { status: 401 }));
  await expect(pending).rejects.toMatchObject({ code: "stale_session" });
});
