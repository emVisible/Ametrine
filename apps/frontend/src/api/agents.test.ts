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

const { agentsAPI } = await import("./agents");
const originalFetch = globalThis.fetch;

afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
});

describe("agents API", () => {
  it("lists agent cards and drives delegation list/issue/revoke endpoints", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        return {
          ok: true,
          status: 200,
          json: async () => ({ code: 0, message: "ok", data: { items: [], total: 0 } }),
        };
      }),
    );
    await agentsAPI.list();
    await agentsAPI.get("amy");
    await agentsAPI.listDelegations("amy", true);
    await agentsAPI.issueDelegation("amy", {
      scopes: ["pa:agent"],
      ttl_seconds: 900,
      session_id: "s1",
      reason: "nightly",
    });
    await agentsAPI.revokeDelegation("amy", "jti-1");
    await agentsAPI.revokeAllDelegations("amy");
    expect(calls[0]?.url).toContain("/agents");
    expect(calls[1]?.url).toContain("/agents/amy");
    expect(calls[2]?.url).toContain("/agents/amy/delegations?include_revoked=true");
    expect(calls[3]?.url).toContain("/agents/amy/delegations");
    expect(calls[3]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[3]?.init?.body))).toEqual({
      scopes: ["pa:agent"],
      ttl_seconds: 900,
      session_id: "s1",
      reason: "nightly",
    });
    expect(calls[4]?.url).toContain("/agents/amy/delegations/jti-1");
    expect(calls[4]?.init?.method).toBe("DELETE");
    expect(calls[5]?.url).toContain("/agents/amy/delegations");
    expect(calls[5]?.init?.method).toBe("DELETE");

    await agentsAPI.listA2aPublications();
    await agentsAPI.publishA2a("amy");
    await agentsAPI.disableA2aPublication("pub-1");
    await agentsAPI.updateA2aPublication("pub-1", { allow_requests: true });
    await agentsAPI.listA2aRequests({
      status: "pending",
      public_id: "a2a_abc",
    });
    await agentsAPI.acceptA2aRequest("req-1", "looks good");
    await agentsAPI.rejectA2aRequest("req-2");
    await agentsAPI.dispatchA2aRequest("req-1", { workspace_id: "ws-1" });
    await agentsAPI.startA2aRequest("req-1");
    expect(calls[6]?.url).toContain("/a2a/publications");
    expect(calls[6]?.init?.method ?? "GET").toBe("GET");
    expect(calls[7]?.url).toContain("/a2a/publications");
    expect(calls[7]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[7]?.init?.body))).toEqual({ agent_id: "amy" });
    expect(calls[8]?.url).toContain("/a2a/publications/pub-1");
    expect(calls[8]?.init?.method).toBe("DELETE");
    expect(calls[9]?.url).toContain("/a2a/publications/pub-1");
    expect(calls[9]?.init?.method).toBe("PATCH");
    expect(JSON.parse(String(calls[9]?.init?.body))).toEqual({
      allow_requests: true,
    });
    expect(calls[10]?.url).toContain(
      "/a2a/requests?status=pending&public_id=a2a_abc",
    );
    expect(calls[10]?.init?.method ?? "GET").toBe("GET");
    expect(calls[11]?.url).toContain("/a2a/requests/req-1/accept");
    expect(calls[11]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[11]?.init?.body))).toEqual({
      note: "looks good",
    });
    expect(calls[12]?.url).toContain("/a2a/requests/req-2/reject");
    expect(calls[12]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[12]?.init?.body))).toEqual({ note: "" });
    expect(calls[13]?.url).toContain("/a2a/requests/req-1/dispatch");
    expect(calls[13]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[13]?.init?.body))).toEqual({
      workspace_id: "ws-1",
    });
    expect(calls[14]?.url).toContain("/a2a/requests/req-1/start");
    expect(calls[14]?.init?.method).toBe("POST");
  });
});
