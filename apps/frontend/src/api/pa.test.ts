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

const { paAPI } = await import("./pa");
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

describe("pa API", () => {
  it("creates/lists/controls tasks with expected endpoints and payloads", async () => {
    const calls = mockFetch({ items: [], total: 0, has_more: false, limit: 50, offset: 0 });
    await paAPI.createTask({ goal: "修复登录", title: "修复登录" });
    await paAPI.listTasks({ stage: "working", q: "登录", limit: 20 });
    await paAPI.controlTask("t1", { action: "stop" });
    await paAPI.timeline("t1", { after_seq: 5, limit: 50 });
    expect(calls[0]?.url).toContain("/pa/tasks");
    expect(calls[0]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[0]?.init?.body))).toMatchObject({
      goal: "修复登录",
      title: "修复登录",
    });
    expect(calls[1]?.url).toContain("/pa/tasks?");
    expect(calls[1]?.url).toContain("stage=working");
    expect(calls[1]?.url).toContain("q=%E7%99%BB%E5%BD%95");
    expect(calls[2]?.url).toContain("/pa/tasks/t1/control");
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({ action: "stop" });
    expect(calls[3]?.url).toContain("/pa/tasks/t1/timeline?after_seq=5&limit=50");
  });

  it("lists/answers attention and notifications", async () => {
    const calls = mockFetch({ items: [], total: 0 });
    await paAPI.listAttention({ status: "pending", task_id: "t1" });
    await paAPI.respondAttention("a1", { outcome: "allowed-once" });
    await paAPI.respondAttention("a2", { option: "main" });
    await paAPI.respondAttention("a3", { answer: "feature-x" });
    await paAPI.listNotifications({ status: "pending" });
    await paAPI.withdrawNotification("n1");
    expect(calls[0]?.url).toContain("/pa/attention?");
    expect(calls[0]?.url).toContain("status=pending");
    expect(calls[0]?.url).toContain("task_id=t1");
    expect(calls[1]?.url).toContain("/pa/attention/a1/respond");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({ outcome: "allowed-once" });
    expect(calls[2]?.url).toContain("/pa/attention/a2/respond");
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({ option: "main" });
    expect(calls[3]?.url).toContain("/pa/attention/a3/respond");
    expect(JSON.parse(String(calls[3]?.init?.body))).toEqual({ answer: "feature-x" });
    expect(calls[4]?.url).toContain("/pa/notifications?status=pending");
    expect(calls[5]?.url).toContain("/pa/notifications/n1/withdraw");
  });

  it("calls health, effects and input endpoints", async () => {
    const calls = mockFetch({ status: "ok", items: [], generated_at: "" });
    await paAPI.health();
    await paAPI.listEffects({ status: "dead" });
    await paAPI.enqueueInput("t1", { text: "more", request_id: "r1" });
    expect(calls[0]?.url).toContain("/pa/health");
    expect(calls[1]?.url).toContain("/pa/effects?status=dead");
    expect(calls[2]?.url).toContain("/pa/tasks/t1/inputs");
    expect(JSON.parse(String(calls[2]?.init?.body))).toEqual({
      text: "more",
      request_id: "r1",
    });
  });

  it("sends control meta (preflight override) and creates tasks with delivery preset", async () => {
    const calls = mockFetch({ ok: true, presets: [] });
    await paAPI.createTask({ goal: "写报告", deliverable_preset: "report" });
    await paAPI.controlTask("t1", {
      action: "done",
      meta: { preflight_override_reason: "用户确认先交付" },
    });
    expect(JSON.parse(String(calls[0]?.init?.body))).toMatchObject({
      goal: "写报告",
      deliverable_preset: "report",
    });
    expect(calls[1]?.url).toContain("/pa/tasks/t1/control");
    expect(JSON.parse(String(calls[1]?.init?.body))).toEqual({
      action: "done",
      meta: { preflight_override_reason: "用户确认先交付" },
    });
  });

  it("calls project understanding endpoints", async () => {
    const calls = mockFetch({ items: [], total: 0, workspace_id: "p1" });
    await paAPI.projectUnderstandings("p1", {
      kind: "gotcha",
      include_stale: true,
      include_candidates: true,
      q: "测试",
    });
    await paAPI.addProjectUnderstanding("p1", {
      kind: "architecture",
      text: "核心模块位于 src/core.py",
      scope: { type: "path", value: "src/core.py" },
      evidence: [{ type: "file", path: "src/core.py" }],
    });
    await paAPI.confirmProjectUnderstanding("p1", "c1");
    await paAPI.rejectProjectUnderstanding("p1", "c2", "证据不足");
    await paAPI.verifyProjectUnderstanding("p1", "c1");
    await paAPI.supersedeProjectUnderstanding("p1", "c1", { text: "更新后的理解" });
    await paAPI.retractProjectUnderstanding("p1", "c1", "过期");
    await paAPI.distillProjectUnderstanding("p1");
    expect(calls[0]?.url).toContain(
      "/pa/projects/p1/understandings?kind=gotcha&include_stale=true&include_candidates=true&q=",
    );
    expect(calls[1]?.url).toContain("/pa/projects/p1/understandings");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]?.init?.body))).toMatchObject({
      kind: "architecture",
      evidence: [{ type: "file", path: "src/core.py" }],
    });
    expect(calls[2]?.url).toContain("/understandings/c1/confirm");
    expect(calls[3]?.url).toContain("/understandings/c2/reject");
    expect(JSON.parse(String(calls[3]?.init?.body))).toEqual({ reason: "证据不足" });
    expect(calls[4]?.url).toContain("/understandings/c1/verify");
    expect(calls[5]?.url).toContain("/understandings/c1/supersede");
    expect(calls[6]?.url).toContain("/understandings/c1/retract");
    expect(calls[7]?.url).toContain("/understandings/distill");
  });

  it("lists proactive sources/triggers/policy", async () => {
    const calls = mockFetch({ items: [], total: 0 });
    await paAPI.listSources();
    await paAPI.createSource({ kind: "file", title: "Inbox", config: { path: "/tmp/inbox" } });
    await paAPI.pollSource("s1");
    await paAPI.listTriggers({ status: "inbox", limit: 20 });
    await paAPI.triggerAction("tr 1", "dispatch");
    await paAPI.getPolicy();
    await paAPI.updatePolicy({ accept_mode: "auto", rules: [], base_revision: 1, confirm: true });
    expect(calls[0]?.url).toContain("/pa/sources");
    expect(calls[1]?.url).toContain("/pa/sources");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(calls[2]?.url).toContain("/pa/sources/s1/poll");
    expect(calls[3]?.url).toContain("/pa/triggers?status=inbox&limit=20");
    expect(calls[4]?.url).toContain("/pa/triggers/tr%201/dispatch");
    expect(calls[5]?.url).toContain("/pa/policy");
    expect(JSON.parse(String(calls[6]?.init?.body))).toMatchObject({
      accept_mode: "auto",
      base_revision: 1,
      confirm: true,
    });
  });
});
