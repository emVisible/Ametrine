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

const { offlineAPI } = await import("./offline");
const useAuthStore = (await import("../stores/useAuthStore")).default;
const originalFetch = globalThis.fetch;

afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
  useAuthStore.getState().logout();
});

describe("offlineAPI.sync", () => {
  it("拒绝离线包时保留登录态并透出服务端失效原因", async () => {
    useAuthStore.getState().login({ token: "user-jwt", user: { id: 1 } as never });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 401,
        text: async () =>
          JSON.stringify({
            code: 401,
            message: "离线授权包已因权限变更失效，请联网重新签发",
            data: null,
          }),
      })),
    );
    await expect(
      offlineAPI.sync("offp_stale", [
        {
          op_id: "op-1",
          doc_id: "doc-1",
          replica_id: "r1",
          kind: "set",
          field: "title",
          value: "x",
          base_op_id: null,
        },
      ]),
    ).rejects.toThrow("离线授权包已因权限变更失效");
    expect(useAuthStore.getState().token).toBe("user-jwt");
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
  });

  it("把 op-log 作为 body 发到 /api/offline/sync", async () => {
    useAuthStore.getState().login({ token: "user-jwt", user: { id: 1 } as never });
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
              ok: true,
              pack: { jti: "j1", tenant_id: 1, acl_epoch: 0, expires_at: "2026-12-24T00:00:00Z" },
              counts: { accepted: 0, duplicates: 0, conflicts: 0, rejected: 0 },
              accepted: [],
              duplicates: [],
              conflicts: [],
              rejected: [],
              docs: [],
            },
          }),
        };
      }),
    );
    const ops = [
      {
        op_id: "op-1",
        doc_id: "doc-1",
        replica_id: "r1",
        kind: "set" as const,
        field: "title" as const,
        value: "x",
        base_op_id: null,
      },
    ];
    await offlineAPI.sync("offp_tok", ops);
    expect(calls[0]?.url).toContain("/api/offline/sync");
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({
      pack: "offp_tok",
      ops,
    });
  });
});
