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

const { inferenceAPI } = await import("./inference");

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

describe("inferenceAPI costs endpoints", () => {
  it("calls GET /inference/costs and unwraps data", async () => {
    const payload = {
      currency: "USD",
      monthly_budget: null,
      budget: { enabled: false, level: "disabled" },
      prices: [],
    };
    const calls = mockFetch(payload);
    const result = await inferenceAPI.costs();
    expect(calls[0]?.url).toContain("/inference/costs");
    expect(calls[0]?.url).not.toContain("/costs/settings");
    expect(calls[0]?.init?.method ?? "GET").toBe("GET");
    expect(result).toEqual(payload);
  });

  it("PUTs cost settings and model prices with JSON bodies", async () => {
    const calls = mockFetch({ ok: true });
    await inferenceAPI.updateCostSettings({ currency: "CNY", monthly_budget: 100 });
    await inferenceAPI.upsertPrice({
      provider_id: 3,
      model: "deepseek-chat",
      input_price: 2,
      output_price: 8,
      cache_read_price: null,
    });
    expect(calls[0]?.url).toContain("/inference/costs/settings");
    expect(calls[0]?.init?.method).toBe("PUT");
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({
      currency: "CNY",
      monthly_budget: 100,
    });
    expect(calls[1]?.url).toContain("/inference/costs/prices");
    expect(calls[1]?.init?.method).toBe("PUT");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      provider_id: 3,
      model: "deepseek-chat",
      input_price: 2,
      output_price: 8,
      cache_read_price: null,
    });
  });

  it("DELETEs a price by id", async () => {
    const calls = mockFetch({ ok: true });
    await inferenceAPI.deletePrice(42);
    expect(calls[0]?.url).toContain("/inference/costs/prices/42");
    expect(calls[0]?.init?.method).toBe("DELETE");
  });

  it("encodes usage summary params and keeps mode optional", async () => {
    const calls = mockFetch({ days: 30, currency: "USD", items: [], totals: {} });
    await inferenceAPI.usageSummary(30, "remote");
    await inferenceAPI.usageSummary();
    expect(calls[0]?.url).toContain("/inference/usage/summary?days=30&mode=remote");
    expect(calls[1]?.url).toContain("/inference/usage/summary?days=7");
    expect(calls[1]?.url).not.toContain("mode=");
  });
});
