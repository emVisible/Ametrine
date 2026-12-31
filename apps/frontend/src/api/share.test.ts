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

describe("share project API", () => {
  it("creates project contracts and reads the shared project snapshot with capability token", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        const url = String(input);
        return {
          ok: true,
          status: 200,
          json: async () => ({
            code: 0,
            message: "ok",
            data: url.includes("/project")
              ? {
                  contract_id: "c2",
                  resource_type: "project",
                  project: {
                    id: "w1",
                    name: "Apollo 项目",
                    slug: "apollo",
                    revision: 7,
                    updated_at: "2026-12-29T00:00:00+00:00",
                  },
                  brief: { text: "<project_state/>", revision: 7, sections: {}, truncated: false },
                  state: {
                    focus: "完成项目黑板共享",
                    brief: "",
                    decisions: [],
                    constraints: [],
                    open_loops: [],
                    next_steps: [],
                    notes: [],
                    recent_changes: [],
                  },
                  mode: "trusted_local_node",
                  scopes: ["read"],
                  key_version: 1,
                  capabilities: {},
                  degraded: [],
                  degraded_reasons: {},
                  notice: "",
                  recall_notice: "",
                }
              : { id: "c2", resource_type: "project" },
          }),
        };
      }),
    );
    await shareAPI.create({
      grantee_tenant_id: 3,
      resource_type: "project",
      resource_id: "w1",
      mode: "trusted_local_node",
      scopes: ["read"],
    });
    expect(calls[0]?.url).toContain("/share/contracts");
    expect(JSON.parse(String(calls[0]?.init?.body))).toMatchObject({
      resource_type: "project",
      resource_id: "w1",
      scopes: ["read"],
    });

    const snapshot = await shareAPI.projectAccess("c2", "cap_token");
    expect(calls[1]?.url).toContain("/share/access/contracts/c2/project");
    expect((calls[1]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer cap_token",
    );
    expect(snapshot.project.name).toBe("Apollo 项目");
    expect(snapshot.state.focus).toBe("完成项目黑板共享");
  });

  it("surfaces server error detail for denied project access", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 404,
        text: async () => JSON.stringify({ message: "共享项目不存在或已归档", data: null }),
      })),
    );
    await expect(shareAPI.projectAccess("c2", "cap_bad")).rejects.toThrow(
      "共享项目不存在或已归档",
    );
  });
});

describe("share agent task API", () => {
  it("creates agent task contracts and reads the task snapshot with capability token", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        const url = String(input);
        return {
          ok: true,
          status: 200,
          json: async () => ({
            code: 0,
            message: "ok",
            data: url.includes("/agent-task")
              ? {
                  contract_id: "c3",
                  resource_type: "agent_task",
                  task: { id: "t1", title: "发布检查任务", stage: "running" },
                  latest_report: {
                    state: "progress",
                    summary: "已完成构建，等待部署确认",
                    next_action: "确认部署",
                    source: "worker",
                  },
                  evidence: [{ kind: "file", summary: "报告", hash: "h1" }],
                  attention: [
                    { kind: "approval", human_action: "请确认部署", status: "pending" },
                  ],
                  mode: "trusted_local_node",
                  scopes: ["read"],
                  key_version: 1,
                  capabilities: {},
                  degraded: [],
                  degraded_reasons: {},
                  notice: "",
                  recall_notice: "",
                }
              : { id: "c3", resource_type: "agent_task" },
          }),
        };
      }),
    );
    await shareAPI.create({
      grantee_tenant_id: 4,
      resource_type: "agent_task",
      resource_id: "t1",
      mode: "trusted_local_node",
      scopes: ["read"],
    });
    expect(calls[0]?.url).toContain("/share/contracts");
    expect(JSON.parse(String(calls[0]?.init?.body))).toMatchObject({
      resource_type: "agent_task",
      resource_id: "t1",
      scopes: ["read"],
    });

    const snapshot = await shareAPI.agentTaskAccess("c3", "cap_token");
    expect(calls[1]?.url).toContain("/share/access/contracts/c3/agent-task");
    expect((calls[1]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer cap_token",
    );
    expect(snapshot.task.stage).toBe("running");
    expect(snapshot.latest_report?.summary).toContain("构建");
    expect(snapshot.evidence).toHaveLength(1);
    expect(snapshot.attention).toHaveLength(1);
  });

  it("surfaces server error detail for denied task access", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 404,
        text: async () => JSON.stringify({ message: "共享任务不存在", data: null }),
      })),
    );
    await expect(shareAPI.agentTaskAccess("c3", "cap_bad")).rejects.toThrow(
      "共享任务不存在",
    );
  });
});

describe("share collaboration notes API", () => {
  it("lists, creates and resolves contract notes", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        const url = String(input);
        return {
          ok: true,
          status: 200,
          json: async () => ({
            code: 0,
            message: "ok",
            data: url.includes("/notes")
              ? url.includes("/resolve")
                ? {
                    id: "n1",
                    contract_id: "c1",
                    author_side: "grantee",
                    kind: "suggestion",
                    body: "补充验收",
                    status: "accepted",
                  }
                : init?.method === "POST"
                  ? {
                      id: "n1",
                      contract_id: "c1",
                      author_side: "grantee",
                      kind: "suggestion",
                      body: "补充验收",
                      status: "open",
                    }
                  : {
                      contract_id: "c1",
                      side: "owner",
                      notes: [
                        {
                          id: "n1",
                          contract_id: "c1",
                          author_side: "grantee",
                          kind: "suggestion",
                          body: "补充验收",
                          status: "open",
                        },
                      ],
                    }
              : { id: "c1" },
          }),
        };
      }),
    );
    const listed = await shareAPI.listNotes("c1");
    expect(calls[0]?.url).toContain("/share/contracts/c1/notes");
    expect(listed.notes[0]?.body).toBe("补充验收");

    const created = await shareAPI.createNote("c1", {
      kind: "suggestion",
      body: "补充验收",
    });
    expect(calls[1]?.url).toContain("/share/contracts/c1/notes");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      kind: "suggestion",
      body: "补充验收",
    });
    expect(created.status).toBe("open");

    const resolved = await shareAPI.resolveNote("c1", "n1", "accepted");
    expect(calls[2]?.url).toContain("/share/contracts/c1/notes/n1/resolve");
    expect(calls[2]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({
      decision: "accepted",
    });
    expect(resolved.status).toBe("accepted");
  });
});

describe("share write collaboration API", () => {
  it("lists/resolves proposals and submits project proposals/task inputs with capability tokens", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        calls.push({ url, init });
        if (url.includes("/project/proposals")) {
          return {
            ok: true,
            status: 200,
            json: async () =>
              init?.method === "POST"
                ? {
                    data: {
                      id: "p1",
                      contract_id: "c1",
                      kind: "decision",
                      text: "采用方案 A",
                      status: "open",
                    },
                  }
                : {
                    data: {
                      contract_id: "c1",
                      proposals: [],
                    },
                  },
          };
        }
        if (url.includes("/agent-task/inputs")) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              data: {
                id: "i1",
                task_id: "t1",
                kind: "message",
                text: "补充测试",
                status: "pending",
                source: "share_contract",
                idempotent: false,
              },
            }),
          };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({
            code: 0,
            message: "ok",
            data: url.includes("/resolve")
              ? { id: "p1", status: "accepted" }
              : { contract_id: "c1", side: "owner", proposals: [] },
          }),
        };
      }),
    );

    await shareAPI.listProposals("c1");
    expect(calls[0]?.url).toContain("/share/contracts/c1/proposals");
    expect(calls[0]?.init?.method ?? "GET").toBe("GET");

    await shareAPI.resolveProposal("c1", "p1", "accepted");
    expect(calls[1]?.url).toContain("/share/contracts/c1/proposals/p1/resolve");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({ decision: "accepted" });

    await shareAPI.submitProjectProposal("c1", "cap_w", {
      kind: "decision",
      text: "采用方案 A",
    });
    expect(calls[2]?.url).toContain("/share/access/contracts/c1/project/proposals");
    expect(calls[2]?.init?.method).toBe("POST");
    expect((calls[2]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer cap_w",
    );
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({
      kind: "decision",
      text: "采用方案 A",
    });

    const tokenList = await shareAPI.listProjectProposalsWithToken("c1", "cap_r");
    expect(calls[3]?.url).toContain("/share/access/contracts/c1/project/proposals");
    expect((calls[3]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer cap_r",
    );
    expect(tokenList.proposals).toEqual([]);

    const taskInput = await shareAPI.submitTaskInput("c1", "cap_w", {
      text: "补充测试",
      request_id: "r1",
    });
    expect(calls[4]?.url).toContain("/share/access/contracts/c1/agent-task/inputs");
    expect(calls[4]?.init?.method).toBe("POST");
    expect((calls[4]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer cap_w",
    );
    expect(JSON.parse(String(calls[4]?.init?.body))).toEqual({
      text: "补充测试",
      request_id: "r1",
    });
    expect(taskInput.source).toBe("share_contract");
  });
});

describe("share memory API", () => {
  it("creates memory contracts with optional ids and reads the shared memory snapshot", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        const url = String(input);
        return {
          ok: true,
          status: 200,
          json: async () => ({
            code: 0,
            message: "ok",
            data: url.includes("/memory")
              ? {
                  contract_id: "c4",
                  resource_type: "memory",
                  memory: {
                    scope: "selected",
                    count: 1,
                    truncated: false,
                    items: [
                      {
                        id: "m1",
                        memory_type: "preference",
                        text: "我喜欢乌龙茶",
                        summary: "",
                        space: "user_core",
                        pinned: false,
                        certified: true,
                        updated_at: "2026-12-30T00:00:00Z",
                      },
                    ],
                  },
                  mode: "trusted_local_node",
                  scopes: ["read"],
                  key_version: 1,
                  capabilities: {},
                  degraded: [],
                  degraded_reasons: {},
                  notice: "",
                  recall_notice: "",
                }
              : { id: "c4", resource_type: "memory" },
          }),
        };
      }),
    );
    await shareAPI.create({
      grantee_tenant_id: 9,
      resource_type: "memory",
      resource_id: "3",
      mode: "trusted_local_node",
      scopes: ["read"],
      meta: { memory_ids: ["m1"] },
    });
    expect(calls[0]?.url).toContain("/share/contracts");
    expect(calls[0]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[0]?.init?.body))).toMatchObject({
      resource_type: "memory",
      resource_id: "3",
      meta: { memory_ids: ["m1"] },
    });
    const snapshot = await shareAPI.memoryAccess("c4", "cap_token");
    expect(calls[1]?.url).toContain("/share/access/contracts/c4/memory");
    expect((calls[1]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer cap_token",
    );
    expect(snapshot.memory.items[0]?.text).toBe("我喜欢乌龙茶");
    expect(snapshot.memory.scope).toBe("selected");
  });
});

describe("share dispute governance API", () => {
  it("lists, opens, details, adds entries, resolves and withdraws disputes", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        calls.push({ url, init });
        const payload = url.includes("/disputes")
          ? url.endsWith("/disputes") && (!init?.method || init.method === "GET")
            ? {
                contract_id: "c1",
                side: "grantee",
                counts: { open: 1, resolved: 0, withdrawn: 0, total: 1 },
                disputes: [
                  {
                    id: "d1",
                    contract_id: "c1",
                    opened_by_side: "grantee",
                    kind: "deliverable_quality",
                    body: "缺少验收说明",
                    requested_remedy: "补充说明",
                    status: "open",
                    resolution: null,
                    resolution_note: "",
                    entries_count: 0,
                  },
                ],
              }
            : url.endsWith("/entries")
              ? {
                  id: "e1",
                  dispute_id: "d1",
                  author_side: "owner",
                  kind: "statement",
                  body: "收到",
                }
              : url.endsWith("/resolve")
                ? { id: "d1", status: "resolved", resolution: "upheld" }
                : url.endsWith("/withdraw")
                  ? { id: "d1", status: "withdrawn" }
                  : {
                      id: "d1",
                      contract_id: "c1",
                      opened_by_side: "grantee",
                      kind: "deliverable_quality",
                      body: "缺少验收说明",
                      requested_remedy: "补充说明",
                      status: "open",
                      resolution: null,
                      resolution_note: "",
                      entries: [],
                    }
          : { id: "c1" };
        return {
          ok: true,
          status: 200,
          json: async () => ({ code: 0, message: "ok", data: payload }),
        };
      }),
    );

    const listed = await shareAPI.listDisputes("c1");
    expect(calls[0]?.url).toContain("/share/contracts/c1/disputes");
    expect(calls[0]?.init?.method ?? "GET").toBe("GET");
    expect(listed.counts.open).toBe(1);

    const created = await shareAPI.createDispute("c1", {
      kind: "deliverable_quality",
      body: "缺少验收说明",
      requested_remedy: "补充说明",
    });
    expect(calls[1]?.url).toContain("/share/contracts/c1/disputes");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      kind: "deliverable_quality",
      body: "缺少验收说明",
      requested_remedy: "补充说明",
    });
    expect(created.id).toBe("d1");

    const detail = await shareAPI.getDispute("c1", "d1");
    expect(calls[2]?.url).toContain("/share/contracts/c1/disputes/d1");
    expect(detail.entries).toEqual([]);

    const entry = await shareAPI.addDisputeEntry("c1", "d1", {
      kind: "statement",
      body: "收到",
    });
    expect(calls[3]?.url).toContain("/share/contracts/c1/disputes/d1/entries");
    expect(calls[3]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[3]?.init?.body))).toEqual({
      kind: "statement",
      body: "收到",
    });
    expect(entry.id).toBe("e1");

    const resolved = await shareAPI.resolveDispute("c1", "d1", {
      decision: "upheld",
      note: "补充验收说明",
    });
    expect(calls[4]?.url).toContain("/share/contracts/c1/disputes/d1/resolve");
    expect(calls[4]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[4]?.init?.body))).toEqual({
      decision: "upheld",
      note: "补充验收说明",
    });
    expect(resolved.status).toBe("resolved");

    const withdrawn = await shareAPI.withdrawDispute("c1", "d1");
    expect(calls[5]?.url).toContain("/share/contracts/c1/disputes/d1/withdraw");
    expect(calls[5]?.init?.method).toBe("POST");
    expect(withdrawn.status).toBe("withdrawn");
  });
});

describe("share e2ee access API", () => {
  it("fetches opaque wrapped key and ciphertext with capability token", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ url: String(input), init });
        const url = String(input);
        const data = url.endsWith("/key")
          ? {
              contract_id: "c-e2ee",
              mode: "e2ee_space",
              key_version: 1,
              wrap_scheme: "client_opaque",
              opaque: true,
              wrapped_key: "wrapped-opaque",
            }
          : {
              contract_id: "c-e2ee",
              mode: "e2ee_space",
              content_version: 1,
              ciphertext: "cipher-opaque",
              bytes: 14,
              key_version: 1,
            };
        return {
          ok: true,
          status: 200,
          json: async () => ({ code: 0, message: "ok", data }),
        };
      }),
    );
    const key = await shareAPI.accessKey("c-e2ee", "cap_tok");
    const content = await shareAPI.accessContent("c-e2ee", "cap_tok");
    expect(calls[0]?.url).toContain("/share/access/contracts/c-e2ee/key");
    expect(calls[1]?.url).toContain("/share/access/contracts/c-e2ee/content");
    const headers0 = calls[0]?.init?.headers as Record<string, string>;
    const headers1 = calls[1]?.init?.headers as Record<string, string>;
    expect(headers0.Authorization).toBe("Bearer cap_tok");
    expect(headers1.Authorization).toBe("Bearer cap_tok");
    expect(key.opaque).toBe(true);
    expect(key.wrapped_key).toBe("wrapped-opaque");
    expect(content.ciphertext).toBe("cipher-opaque");
  });
});
