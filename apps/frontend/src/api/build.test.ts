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
    await buildAPI.send("s1", "hello", [], "steer", [
      { type: "kb_database", name: "kb", label: "kb" },
    ]);
    await buildAPI.continueSession("s1");
    await buildAPI.killJob("s1", "bash-1");
    await buildAPI.command("s1", "/compact");
    await buildAPI.refCandidates("w1", "guide");
    await buildAPI.importArtifact("s1", "a1", {
      database_name: "kb",
      collection_name: "docs",
      confirm: true,
    });
    expect(calls[0]?.url).toContain("/build/sessions/s1/messages");
    const body = JSON.parse(String(calls[0]?.init?.body)) as {
      mode?: string;
      context_refs?: unknown[];
    };
    expect(body.mode).toBe("steer");
    expect(body.context_refs).toHaveLength(1);
    expect(calls[1]?.url).toContain("/build/sessions/s1/continue");
    expect(calls[2]?.url).toContain("/build/sessions/s1/jobs/bash-1/kill");
    expect(calls[3]?.url).toContain("/build/sessions/s1/command");
    expect(JSON.parse(String(calls[3]?.init?.body))).toEqual({
      command: "/compact",
    });
    expect(calls[4]?.url).toContain("/build/refs/candidates?workspace_id=w1&q=guide");
    expect(calls[5]?.url).toContain("/build/sessions/s1/artifacts/a1/import-kb");
    expect(JSON.parse(String(calls[5]?.init?.body))).toEqual({
      database_name: "kb",
      collection_name: "docs",
      confirm: true,
    });
  });

  it("encodes workspace files and git endpoints", async () => {
    const calls = mockFetch({});
    await buildAPI.workspaceTree("w1", "src/a b");
    await buildAPI.workspaceFile("w1", "src/a b.ts");
    await buildAPI.workspaceGitStatus("w1");
    await buildAPI.workspaceGitDiff("w1", "a.ts", "HEAD~1");
    await buildAPI.workspaceGitCommit("w1", "msg", true);
    expect(calls[0]?.url).toContain("/build/workspaces/w1/files/tree?path=src%2Fa+b");
    expect(calls[1]?.url).toContain(
      "/build/workspaces/w1/files/content?path=src%2Fa%20b.ts",
    );
    expect(calls[2]?.url).toContain("/build/workspaces/w1/git/status");
    expect(calls[3]?.url).toContain("/build/workspaces/w1/git/diff?");
    expect(calls[3]?.url).toContain("path=a.ts");
    expect(calls[3]?.url).toContain("base=HEAD%7E1");
    expect(calls[4]?.url).toContain("/build/workspaces/w1/git/commit");
    expect(calls[4]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[4]?.init?.body))).toEqual({
      message: "msg",
      confirm: true,
    });
  });

  it("posts artifact reveal requests", async () => {
    const calls = mockFetch({ ok: true, path: "article.md" });
    await buildAPI.revealArtifact("s1", "a1");
    expect(calls[0]?.url).toContain("/build/sessions/s1/artifacts/a1/reveal");
    expect(calls[0]?.init?.method).toBe("POST");
  });

  it("reads artifact versions, restores with confirm and purges via DELETE", async () => {
    const calls = mockFetch({ ok: true });
    await buildAPI.artifactVersions("s1", "a1");
    await buildAPI.restoreArtifact("s1", "a1", "v1");
    await buildAPI.restoreArtifact("s1", "a1", null);
    await buildAPI.purgeArtifact("s1", "a1");
    expect(calls[0]?.url).toContain("/build/sessions/s1/artifacts/a1/versions");
    expect(calls[0]?.init?.method ?? "GET").toBe("GET");
    expect(calls[1]?.url).toContain("/build/sessions/s1/artifacts/a1/restore");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      version_id: "v1",
      confirm: true,
    });
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({
      version_id: null,
      confirm: true,
    });
    expect(calls[3]?.url).toContain("/build/sessions/s1/artifacts/a1?confirm=true");
    expect(calls[3]?.init?.method).toBe("DELETE");
  });

  it("manages read-only local roots and lists bounded folder entries", async () => {
    const calls = mockFetch({ roots: [] });
    await buildAPI.localRoots();
    await buildAPI.addLocalRoot("~/Documents/notes");
    await buildAPI.localEntries("r1", "sub dir", "plan");
    await buildAPI.localEntries("r1");
    await buildAPI.removeLocalRoot("r1");
    expect(calls[0]?.url).toContain("/build/local-roots");
    expect(calls[0]?.init?.method ?? "GET").toBe("GET");
    expect(calls[1]?.url).toContain("/build/local-roots");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      path: "~/Documents/notes",
    });
    expect(calls[2]?.url).toContain(
      "/build/local-roots/r1/entries?path=sub+dir&q=plan",
    );
    expect(calls[3]?.url).toMatch(/\/build\/local-roots\/r1\/entries$/);
    expect(calls[4]?.url).toContain("/build/local-roots/r1");
    expect(calls[4]?.init?.method).toBe("DELETE");
  });
});
