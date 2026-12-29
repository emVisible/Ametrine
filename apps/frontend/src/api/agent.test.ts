import { afterEach, describe, expect, it, vi } from "vitest";

const backing = new Map<string, string>();
vi.stubGlobal("localStorage", {
  getItem: (k: string) => backing.get(k) ?? null,
  setItem: (k: string, v: string) => void backing.set(k, String(v)),
  removeItem: (k: string) => void backing.delete(k),
  clear: () => void backing.clear(),
  key: () => null,
  length: 0,
});

const { getAgentPolicy, updateAgentMode, updateAgentPolicy } = await import("./agent");
const { respondAmyInteraction } = await import("./amy");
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
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(input), init });
      return {
        ok: true,
        status: 200,
        json: async () => ({ code: 0, message: "ok", data }),
      };
    }),
  );
  return calls;
}

describe("agent API", () => {
  it("reads policy, updates admin policy and user mode with expected payloads", async () => {
    const calls = mockFetch({ effective: {}, admin_policy: null });
    await getAgentPolicy();
    await updateAgentPolicy({ mode: "chat", tool_groups: { web: { enabled: false } } });
    await updateAgentMode("chat");
    expect(calls[0]?.url).toBe("/api/agent/policy");
    expect(calls[1]?.url).toBe("/api/agent/policy");
    expect(calls[1]?.init?.method).toBe("PUT");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      mode: "chat",
      tool_groups: { web: { enabled: false } },
    });
    expect(calls[2]?.url).toBe("/api/agent/preferences");
    expect(calls[2]?.init?.method).toBe("PUT");
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({ mode: "chat" });
  });

  it("posts Amy interaction responses to the owner-checked endpoint", async () => {
    const calls = mockFetch({ ok: true, interaction_id: "i/1", status: "answered" });
    await respondAmyInteraction("i/1", { outcome: "allowed-once" });
    await respondAmyInteraction("i 2", { option: "main" });
    await respondAmyInteraction("i3", { answer: "feature-x" });
    expect(calls[0]?.url).toBe("/api/chat/amy/interactions/i%2F1/respond");
    expect(calls[0]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({ outcome: "allowed-once" });
    expect(calls[1]?.url).toBe("/api/chat/amy/interactions/i%202/respond");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({ option: "main" });
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({ answer: "feature-x" });
  });

  it("stops the bound agent session through Build cancel payload", async () => {
    const calls = mockFetch({ ok: true, cancelled: true });
    await buildAPI.cancel("s1");
    expect(calls[0]?.url).toBe("/api/build/sessions/s1/cancel");
    expect(calls[0]?.init?.method).toBe("POST");
  });
});
