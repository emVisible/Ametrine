import { afterEach, describe, expect, it, vi } from "vitest";

const backing = new Map<string, string>();
vi.stubGlobal("localStorage", {
  getItem: (k: string) => backing.get(k) ?? null,
  setItem: (k: string, v: string) => void backing.set(k, String(v)),
  removeItem: (k: string) => void backing.delete(k),
  clear: () => backing.clear(),
  key: () => null,
  length: 0,
});

const { buildAPI } = await import("./build");

const originalFetch = globalThis.fetch;

afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
});

interface FetchCall {
  url: string;
  init?: RequestInit;
}

function mockFetch(data: unknown): FetchCall[] {
  const calls: FetchCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return {
      ok: true,
      status: 200,
      json: async () => ({ code: 0, message: "ok", data }),
    };
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

describe("build API session management params", () => {
  it("encodes search, archive filter and pagination on the sessions endpoint", async () => {
    const calls = mockFetch({
      items: [],
      total: 0,
      has_more: false,
      limit: 25,
      offset: 50,
    });
    await buildAPI.sessions({ q: "fix bug", archived: true, limit: 25, offset: 50 });
    const url = calls[0]?.url ?? "";
    expect(url).toContain("/build/sessions?");
    expect(url).toContain("limit=25");
    expect(url).toContain("offset=50");
    expect(url).toContain("q=fix+bug");
    expect(url).toContain("archived=true");
  });

  it("uses PATCH for rename/pin/archive and encodes before/after pagination for events", async () => {
    const calls = mockFetch({});
    await buildAPI.patchSession("s1", { title: "新标题", pinned: true });
    await buildAPI.events("s1", { before_seq: 101, limit: 80 });
    await buildAPI.events("s1", { after_seq: 900, limit: 200 });
    expect(calls[0]?.url).toContain("/build/sessions/s1");
    expect(calls[0]?.init?.method).toBe("PATCH");
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({ title: "新标题", pinned: true }),
    );
    expect(calls[1]?.url).toContain("before_seq=101");
    expect(calls[2]?.url).toContain("after_seq=900");
  });

  it("sends queue/steer mode and continue + job kill endpoints", async () => {
    const calls = mockFetch({});
    await buildAPI.send("s1", "hello", [], "steer");
    await buildAPI.continueSession("s1");
    await buildAPI.killJob("s1", "bash-1");
    expect(calls[0]?.url).toContain("/build/sessions/s1/messages");
    const body = JSON.parse(String(calls[0]?.init?.body)) as { mode?: string };
    expect(body.mode).toBe("steer");
    expect(calls[1]?.url).toContain("/build/sessions/s1/continue");
    expect(calls[2]?.url).toContain("/build/sessions/s1/jobs/bash-1/kill");
  });
});
