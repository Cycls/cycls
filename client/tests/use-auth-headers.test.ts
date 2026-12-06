/**
 * X-Workspace plumbing (workspace FE invariants): the module-level
 * active workspace reaches every hook instance's headers, null (= personal)
 * sends no header, and a share link's `?ws=` reattaches after /fork.
 */
import { renderHook } from "@testing-library/react";
import { describe, test, expect, afterEach, vi } from "vitest";
import { useAuthHeaders, setActiveWorkspace, setAppleEntitlement, fetchAuthed } from "../src/hooks/use-auth-headers";
import { applePurchase } from "../src/lib/apple";
import { useChat } from "../src/hooks/use-chat";

vi.mock("../src/lib/analytics", () => ({ track: vi.fn() }));

afterEach(() => {
  setActiveWorkspace(null);
  setAppleEntitlement(null);
  vi.unstubAllGlobals();
});

describe("X-Workspace header", () => {
  test("absent by default (personal workspace)", async () => {
    const { result } = renderHook(() => useAuthHeaders());
    expect(await result.current.authHeaders()).toEqual({});
  });

  test("set on every hook instance once activated", async () => {
    const a = renderHook(() => useAuthHeaders());
    const b = renderHook(() => useAuthHeaders());
    setActiveWorkspace("t-abc123");
    expect((await a.result.current.authHeaders())["X-Workspace"]).toBe("t-abc123");
    expect((await b.result.current.authHeaders())["X-Workspace"]).toBe("t-abc123");
  });

  test("cleared when switching back to personal", async () => {
    const { result } = renderHook(() => useAuthHeaders());
    setActiveWorkspace("t-abc123");
    setActiveWorkspace(null);
    expect(await result.current.authHeaders()).toEqual({});
  });

  test("composes with the bearer token", async () => {
    const { result } = renderHook(() => useAuthHeaders());
    result.current.setGetToken(async () => "tok");
    setActiveWorkspace("u-user_1");
    expect(await result.current.authHeaders()).toEqual({
      Authorization: "Bearer tok",
      "X-Workspace": "u-user_1",
    });
  });

  // App.tsx wires the token onto three hooks by name. Held per instance, any
  // FOURTH caller sends no Authorization at all and simply 401s — which is
  // exactly what happened to useApps and emptied the Apps tab.
  test("a hook instance nobody wired still authenticates", async () => {
    const wired = renderHook(() => useAuthHeaders());
    wired.result.current.setGetToken(async () => "tok");
    setActiveWorkspace(null);

    const unwired = renderHook(() => useAuthHeaders());
    expect(await unwired.result.current.authHeaders()).toEqual({
      Authorization: "Bearer tok",
    });
  });
});

test("forkShare reattaches ?ws= after the /fork segment", async () => {
  const fetchMock = vi.fn(async (..._args: unknown[]) => new Response(JSON.stringify({ id: "n1" })));
  vi.stubGlobal("fetch", fetchMock);
  const { result } = renderHook(() => useChat());
  await result.current.forkShare("org_1:user_1/tok123?ws=t-abc");
  expect(fetchMock).toHaveBeenCalledWith("/share/org_1:user_1/tok123/fork?ws=t-abc",
    expect.objectContaining({ method: "POST" }));
});

// A tab left in the background: the browser throttles the token's refresh, the cached
// one goes stale, and the first request on coming back was a bare "HTTP 401".
describe("a stale token", () => {
  test("a 401 is asked once more with a token fetched afresh", async () => {
    const { result } = renderHook(() => useAuthHeaders());
    const tokens = vi.fn(async (fresh?: boolean) => (fresh ? "new" : "stale"));
    result.current.setGetToken(tokens);
    const fetchMock = vi.fn(async (_url: string, init: RequestInit) =>
      new Response("", { status: (init.headers as Record<string, string>).Authorization === "Bearer new" ? 200 : 401 }));
    vi.stubGlobal("fetch", fetchMock);
    const res = await fetchAuthed("/chat", { method: "POST", body: "{}", headers: { "Content-Type": "application/json" } });
    expect(res.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(tokens.mock.calls.map((c) => !!c[0])).toEqual([false, true]);
    const again = fetchMock.mock.calls[1][1] as RequestInit;
    expect(again.method).toBe("POST");
    expect(again.body).toBe("{}");                                   // the same request, whole
    expect((again.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
  });

  test("a second 401 is the answer, and nothing else is asked twice", async () => {
    const { result } = renderHook(() => useAuthHeaders());
    result.current.setGetToken(async () => "tok");
    const always = vi.fn(async () => new Response("", { status: 401 }));
    vi.stubGlobal("fetch", always);
    expect((await fetchAuthed("/files")).status).toBe(401);
    expect(always).toHaveBeenCalledTimes(2);
    const forbidden = vi.fn(async () => new Response("", { status: 403 }));
    vi.stubGlobal("fetch", forbidden);
    expect((await fetchAuthed("/files")).status).toBe(403);
    expect(forbidden).toHaveBeenCalledTimes(1);
  });
});

// An iOS subscriber's purchase, as their app saves it to the profile: Apple's JWS, its payload read for the end only.
const jws = (payload: object) => `h.${btoa(JSON.stringify(payload)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")}.s`;

describe("X-Apple-Entitlement header", () => {
  test("goes with every request once set, and stops when cleared", async () => {
    const { result } = renderHook(() => useAuthHeaders());
    setAppleEntitlement("signed.purchase.jws");
    expect((await result.current.authHeaders())["X-Apple-Entitlement"]).toBe("signed.purchase.jws");
    setAppleEntitlement(null);
    expect((await result.current.authHeaders())["X-Apple-Entitlement"]).toBeUndefined();
  });

  test("a saved purchase is live until its end, lapsed after it or once refunded, and nothing when unreadable", () => {
    const now = Date.now();
    expect(applePurchase(jws({ expiresDate: now + 60_000 }))?.live).toBe(true);
    expect(applePurchase(jws({ expiresDate: now - 60_000 }))?.live).toBe(false);
    expect(applePurchase(jws({ expiresDate: now + 60_000, revocationDate: now }))?.live).toBe(false);
    for (const v of [undefined, "pro", { plan: "pro" }, "a.!!!.b"]) expect(applePurchase(v)).toBeNull();
  });

  test("names its plan as the agent names its product (Web.iap), and nothing for one it doesn't name", () => {
    const end = Date.now() + 60_000, names = { "com.example.app.max": "Max (iOS)" };
    expect(applePurchase(jws({ expiresDate: end, productId: "com.example.app.max" }), names)?.plan).toBe("Max (iOS)");
    expect(applePurchase(jws({ expiresDate: end, productId: "com.example.app.gold" }), names)?.plan).toBeUndefined();
    expect(applePurchase(jws({ expiresDate: end, productId: "com.example.app.max" }))?.plan).toBeUndefined();
  });
});
