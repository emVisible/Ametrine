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

const { personalAPI } = await import("./personal");
const originalFetch = globalThis.fetch;

afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
});

describe("personal memory APIs", () => {
  it("calls timeline, manual erase and maintenance rollback endpoints", async () => {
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
    await personalAPI.memorySync("v1:12:abcdef0123456789");
    await personalAPI.memoryTimeline({ space: "relationship:amy", limit: 100 });
    await personalAPI.eraseMemory("mem-1");
    await personalAPI.rollbackMaintenance("job-1");
    await personalAPI.exportMemory();
    await personalAPI.importMemory({ format: "ametrine.memory.v1", version: 1, items: [] }, true);
    await personalAPI.rebuildMemory();
    await personalAPI.memoryJobs(5);
    await personalAPI.companions();
    await personalAPI.createCompanion({ name: "Lin", tagline: "温柔", color: "sky" });
    await personalAPI.updateCompanion("lin", { name: "Lin", archived: true });
    expect(calls[0]?.url).toContain(
      "/personal/memory/sync?cursor=v1%3A12%3Aabcdef0123456789",
    );
    expect(calls[1]?.url).toContain("/personal/memory/timeline?space=relationship%3Aamy&limit=100");
    expect(calls[2]?.url).toContain("/personal/memory/items/mem-1/erase");
    expect(calls[2]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({ confirm: true, reason: "" });
    expect(calls[3]?.url).toContain("/personal/memory/jobs/job-1/rollback");
    expect(calls[3]?.init?.method).toBe("POST");
    expect(calls[4]?.url).toContain("/personal/memory/export");
    expect(calls[5]?.url).toContain("/personal/memory/import");
    expect(JSON.parse(String(calls[5]?.init?.body))).toEqual({
      data: { format: "ametrine.memory.v1", version: 1, items: [] },
      dry_run: true,
    });
    expect(calls[6]?.url).toContain("/personal/memory/rebuild");
    expect(calls[6]?.init?.method).toBe("POST");
    expect(calls[7]?.url).toContain("/personal/memory/jobs?limit=5");
    expect(calls[8]?.url).toContain("/personal/memory/companions");
    expect(calls[9]?.url).toContain("/personal/memory/companions");
    expect(JSON.parse(String(calls[9]?.init?.body))).toEqual({
      name: "Lin",
      tagline: "温柔",
      color: "sky",
    });
    expect(calls[10]?.url).toContain("/personal/memory/companions/lin");
    expect(calls[10]?.init?.method).toBe("PATCH");
    expect(JSON.parse(String(calls[10]?.init?.body))).toEqual({ name: "Lin", archived: true });
  });

  it("calls E2EE device/wrap and ciphertext memory endpoints", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        return {
          ok: true,
          status: 200,
          json: async () => ({ code: 0, message: "ok", data: { ok: true } }),
        };
      }),
    );
    await personalAPI.e2eeListDevices();
    await personalAPI.e2eeRegisterDevice({
      label: "Laptop",
      algorithm: "ECDH-P256",
      public_key_jwk: { kty: "EC", crv: "P-256", x: "x", y: "y" },
    });
    await personalAPI.e2eePutWrap("dev-1", {
      key_version: 1,
      algorithm: "ECDH-P256+HKDF-SHA256+A256GCM",
      wrapped_key: "wrapped",
    });
    await personalAPI.e2eeRevokeDevice("dev-1");
    await personalAPI.e2eeSyncMemory("v1:9", 50);
    await personalAPI.e2eePutMemoryItem("mem-1", {
      key_version: 1,
      alg: "AES-256-GCM",
      nonce: "nonce",
      ciphertext: "ct",
    });
    await personalAPI.e2eeDeleteMemoryItem("mem-1");
    expect(calls[0]?.url).toContain("/personal/e2ee/devices");
    expect(calls[1]?.url).toContain("/personal/e2ee/devices");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      label: "Laptop",
      algorithm: "ECDH-P256",
      public_key_jwk: { kty: "EC", crv: "P-256", x: "x", y: "y" },
    });
    expect(calls[2]?.url).toContain("/personal/e2ee/devices/dev-1/wraps");
    expect(calls[2]?.init?.method).toBe("PUT");
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({
      key_version: 1,
      algorithm: "ECDH-P256+HKDF-SHA256+A256GCM",
      wrapped_key: "wrapped",
    });
    expect(calls[3]?.url).toContain("/personal/e2ee/devices/dev-1/revoke");
    expect(calls[3]?.init?.method).toBe("POST");
    expect(calls[4]?.url).toContain("/personal/e2ee/memory/sync?cursor=v1%3A9&limit=50");
    expect(calls[5]?.url).toContain("/personal/e2ee/memory/items/mem-1");
    expect(calls[5]?.init?.method).toBe("PUT");
    expect(JSON.parse(String(calls[5]?.init?.body))).toEqual({
      key_version: 1,
      alg: "AES-256-GCM",
      nonce: "nonce",
      ciphertext: "ct",
    });
    expect(calls[6]?.url).toContain("/personal/e2ee/memory/items/mem-1");
    expect(calls[6]?.init?.method).toBe("DELETE");
    await personalAPI.e2eeDeleteWrap("dev-1", 2);
    expect(calls[7]?.url).toContain("/personal/e2ee/devices/dev-1/wraps/2");
    expect(calls[7]?.init?.method).toBe("DELETE");
    await personalAPI.e2eeMigratePlaintext({
      source_memory_id: "mem-src",
      vault_item_id: "mig-mem-src",
      confirm: true,
    });
    expect(calls[8]?.url).toContain("/personal/e2ee/memory/migrate");
    expect(calls[8]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[8]?.init?.body))).toEqual({
      source_memory_id: "mem-src",
      vault_item_id: "mig-mem-src",
      confirm: true,
    });
  });

  it("paginates E2EE sync all pages", async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        calls.push(url);
        const second = url.includes("cursor=v1%3A1");
        return {
          ok: true,
          status: 200,
          json: async () => ({
            code: 0,
            message: "ok",
            data: {
              cursor: second ? "v1:2" : "v1:1",
              full: !second,
              has_more: !second,
              head_seq: 2,
              items: [{ item_id: second ? "b" : "a", seq: second ? 2 : 1, key_version: 1, alg: "AES-256-GCM", nonce: "n", ciphertext: "c", deleted: false }],
            },
          }),
        };
      }),
    );
    const items = await personalAPI.e2eeSyncAll(500);
    expect(items.map((i) => i.item_id)).toEqual(["a", "b"]);
    expect(calls.length).toBe(2);
    expect(calls[0]).toContain("limit=500");
    expect(calls[1]).toContain("cursor=v1%3A1");
  });
});

describe("personal charter and instance manifest APIs", () => {
  it("reads/saves charter with CAS body and fetches instance manifest", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        return {
          ok: true,
          status: 200,
          json: async () => ({ code: 0, message: "ok", data: { revision: 1 } }),
        };
      }),
    );
    await personalAPI.charter();
    await personalAPI.saveCharter({
      content: "我的宪章",
      note: "初版",
      base_revision: 0,
      policy: {
        delegation_enabled: true,
        allowed_scopes: ["build:context"],
        max_delegation_ttl_seconds: 600,
        max_active_delegations_per_agent: 3,
        require_delegation_reason: true,
      },
    });
    await personalAPI.instanceManifest();
    expect(calls[0]?.url).toContain("/personal/charter");
    expect(calls[0]?.init?.method).toBe("GET");
    expect(calls[1]?.url).toContain("/personal/charter");
    expect(calls[1]?.init?.method).toBe("PUT");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      content: "我的宪章",
      note: "初版",
      base_revision: 0,
      policy: {
        delegation_enabled: true,
        allowed_scopes: ["build:context"],
        max_delegation_ttl_seconds: 600,
        max_active_delegations_per_agent: 3,
        require_delegation_reason: true,
      },
    });
    expect(calls[2]?.url).toContain("/personal/instance/manifest");
    expect(calls[2]?.init?.method).toBe("GET");
  });
});

describe("personal instance bundle APIs", () => {
  it("exports bundle and calls import dry-run/confirm with exact payload", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        return {
          ok: true,
          status: 200,
          json: async () => ({ code: 0, message: "ok", data: { dry_run: true } }),
        };
      }),
    );
    await personalAPI.exportInstanceBundle();
    await personalAPI.importInstanceBundle({ format: "ametrine.instance.bundle.v1" }, { dryRun: true, confirm: false });
    await personalAPI.importInstanceBundle({ format: "ametrine.instance.bundle.v1" }, { dryRun: false, confirm: true, mode: "merge" });
    expect(calls[0]?.url).toContain("/personal/instance/bundle");
    expect(calls[0]?.init?.method).toBe("GET");
    expect(calls[1]?.url).toContain("/personal/instance/import");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      data: { format: "ametrine.instance.bundle.v1" },
      dry_run: true,
      confirm: false,
      mode: "restore",
    });
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({
      data: { format: "ametrine.instance.bundle.v1" },
      dry_run: false,
      confirm: true,
      mode: "merge",
    });
  });
});
