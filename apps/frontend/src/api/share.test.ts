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

const { shareAPI } = await import("./share");
const originalFetch = globalThis.fetch;

afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
});

describe("share artifact API", () => {
  it("creates artifact contracts and accesses metadata/content with capability token", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        const url = String(input);
        if (url.includes("/artifact/content")) {
          return { ok: true, status: 200, blob: async () => new Blob(["artifact-bytes"]) };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({
            code: 0,
            message: "ok",
            data: url.includes("/artifact")
              ? {
                  contract_id: "c1",
                  resource_type: "artifact",
                  artifact: {
                    id: "a1",
                    title: "报告产物",
                    path: "out/report.md",
                    kind: "file",
                    size: 14,
                    sha256: "abc",
                    workspace_id: "w1",
                  },
                  content_endpoint: "/api/share/access/contracts/c1/artifact/content",
                }
              : { id: "c1", resource_type: "artifact" },
          }),
        };
      }),
    );
    await shareAPI.create({
      grantee_tenant_id: 2,
      resource_type: "artifact",
      resource_id: "a1",
      mode: "trusted_local_node",
      scopes: ["read"],
    });
    expect(calls[0]?.url).toContain("/share/contracts");
    expect(calls[0]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[0]?.init?.body))).toMatchObject({
      resource_type: "artifact",
      resource_id: "a1",
      scopes: ["read"],
    });

    const meta = await shareAPI.artifactAccess("c1", "cap_token");
    expect(calls[1]?.url).toContain("/share/access/contracts/c1/artifact");
    expect((calls[1]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer cap_token",
    );
    expect(meta.artifact.title).toBe("报告产物");

    const blob = await shareAPI.downloadArtifact("c1", "cap_token");
    expect(calls[2]?.url).toContain("/share/access/contracts/c1/artifact/content");
    expect((calls[2]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer cap_token",
    );
    expect(await blob.text()).toBe("artifact-bytes");
  });

  it("surfaces server error detail for denied artifact access", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 403,
        text: async () => JSON.stringify({ message: "共享合同未生效或已失效", data: null }),
      })),
    );
    await expect(shareAPI.artifactAccess("c1", "cap_bad")).rejects.toThrow(
      "共享合同未生效或已失效",
    );
  });
});
