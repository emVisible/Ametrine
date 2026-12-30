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

const { paosAPI } = await import("./paos");
const originalFetch = globalThis.fetch;

afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
});

describe("paos eval API", () => {
  it("fetches the read-only baseline scorecard", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        return {
          ok: true,
          status: 200,
          json: async () => ({
            code: 0,
            message: "ok",
            data: {
              format: "ametrine.paos.eval.v1",
              generated_at: "2026-12-29T00:00:00+00:00",
              tenant_id: 1,
              personal_tenant_id: 1,
              status: "warn",
              score: { pass: 4, warn: 1, fail: 0, total: 5 },
              checks: [
                { id: "charter_configured", status: "warn", detail: { revision: 0 } },
              ],
              metrics: {
                ledger: { rows: 0, verdict: "ledger_ok", errors: 0 },
                memory: {
                  total: 0,
                  by_status: {},
                  active_trusted: 0,
                  active_untrusted_tainted: 0,
                  untrusted_candidates: 0,
                },
                charter: { configured: false, revision: 0, versions: 0 },
                contracts: { owned: {}, received: {}, by_resource_type: {} },
                agent_delegations: {
                  active: 0,
                  revoked: 0,
                  expired: 0,
                  invalid_active: 0,
                },
                tasks: { total: 0, done: 0, terminal: 0, by_stage: {} },
              },
            },
          }),
        };
      }),
    );
    const data = await paosAPI.evalBaseline();
    expect(calls[0]?.url).toContain("/paos/eval/baseline");
    expect(calls[0]?.init?.method ?? "GET").toBe("GET");
    expect(data.status).toBe("warn");
    expect(data.score.total).toBe(5);
  });

  it("surfaces server error details", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 400,
        text: async () => JSON.stringify({ message: "当前账号没有绑定个人租户", data: null }),
      })),
    );
    await expect(paosAPI.evalBaseline()).rejects.toThrow("当前账号没有绑定个人租户");
  });
});
