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
    await agentsAPI.previewA2aOutboundTarget("https://remote.test/card.json");
    await agentsAPI.listA2aOutboundTargets();
    await agentsAPI.registerA2aOutboundTarget("https://remote.test/card.json", "a".repeat(64));
    await agentsAPI.checkA2aOutboundTarget("target-1");
    await agentsAPI.deleteA2aOutboundTarget("target-1");
    await agentsAPI.sendA2aOutboundMessage("target-1", { text: "hi", message_id: "m1" });
    await agentsAPI.listA2aOutboundRequests({ target_id: "target-1", limit: 20 });
    await agentsAPI.refreshA2aOutboundRequest("req-out-1");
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
    expect(calls[15]?.url).toContain("/a2a/outbound/targets/preview");
    expect(calls[15]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[15]?.init?.body))).toEqual({
      card_url: "https://remote.test/card.json",
    });
    expect(calls[16]?.url).toContain("/a2a/outbound/targets");
    expect(calls[16]?.init?.method ?? "GET").toBe("GET");
    expect(calls[17]?.url).toContain("/a2a/outbound/targets");
    expect(calls[17]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[17]?.init?.body))).toEqual({
      card_url: "https://remote.test/card.json",
      expected_card_sha256: "a".repeat(64),
    });
    expect(calls[18]?.url).toContain("/a2a/outbound/targets/target-1/check");
    expect(calls[18]?.init?.method).toBe("POST");
    expect(calls[19]?.url).toContain("/a2a/outbound/targets/target-1");
    expect(calls[19]?.init?.method).toBe("DELETE");
    expect(calls[20]?.url).toContain("/a2a/outbound/targets/target-1/messages");
    expect(calls[20]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[20]?.init?.body))).toEqual({
      text: "hi",
      message_id: "m1",
    });
    expect(calls[21]?.url).toContain(
      "/a2a/outbound/requests?target_id=target-1&limit=20",
    );
    expect(calls[21]?.init?.method ?? "GET").toBe("GET");
    expect(calls[22]?.url).toContain("/a2a/outbound/requests/req-out-1/refresh");
    expect(calls[22]?.init?.method).toBe("POST");
  });
});
