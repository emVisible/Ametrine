import { describe, expect, it } from "vitest";
import {
  attentionReceiptOutcome,
  buildProjectSnapshot,
  buildUnderstandingDraftPrompt,
  classifyApprovalRisk,
  formatResponseSeconds,
  groupTasksByBoard,
  memorySnapshotItems,
  paAttentionKindKey,
  paReportStateKey,
  paReportStateText,
  paStageDetailKey,
  paStageDetailText,
  paStageKey,
  paStageTone,
} from "./pa";

describe("PA presentation utils", () => {
  it("groups tasks into board columns with fallback to review", () => {
    const board = groupTasksByBoard([
      { id: "a", stage: "needs_you" },
      { id: "b", stage: "blocked" },
      { id: "c", stage: "working" },
      { id: "d", stage: "queued" },
      { id: "e", stage: "review_ready" },
      { id: "f", stage: "done" },
      { id: "g", stage: "weird" },
    ]);
    expect(board.needs_you.map((t) => t.id)).toEqual(["a", "b"]);
    expect(board.working.map((t) => t.id)).toEqual(["c", "d"]);
    expect(board.review.map((t) => t.id)).toEqual(["e", "g"]);
    expect(board.ended.map((t) => t.id)).toEqual(["f"]);
  });

  it("maps stage and attention labels/tones", () => {
    expect(paStageKey("needs_you")).toBe("amy.stageNeedsYou");
    expect(paStageKey("unknown")).toBe("amy.stageQueued");
    expect(paStageTone("working")).toBe("accent");
    expect(paStageTone("failed")).toBe("danger");
    expect(paStageTone("review_ready")).toBe("success");
    expect(paAttentionKindKey("approval")).toBe("amy.kindApproval");
    expect(paAttentionKindKey("proactive_candidate")).toBe("amy.kindProactiveCandidate");
  });

  it("reads memory snapshots first and falls back to personal_quote refs", () => {
    expect(
      memorySnapshotItems({
        meta: {
          memory_snapshot: [
            {
              event_id: "ev-000007",
              excerpt: "回答先给结论",
              hash: "h1",
              kind: "note",
              date: "2026-12-22",
              actor: "owner",
            },
            { event_id: "", excerpt: "skip" },
            "not-an-object",
          ],
        },
        context_refs: [
          { type: "personal_quote", event_id: "ev-000009", label: "fallback" },
        ],
      }),
    ).toEqual([
      {
        event_id: "ev-000007",
        excerpt: "回答先给结论",
        hash: "h1",
        kind: "note",
        date: "2026-12-22",
        actor: "owner",
      },
    ]);
    expect(
      memorySnapshotItems({
        meta: {},
        context_refs: [
          { type: "personal_quote", event_id: "ev-000009", label: "先列事实" },
          { type: "personal_quote", event_id: "ev-000010", label: "个人原话 ev-000010" },
          { type: "memory_item", memory_id: "mem-000011", label: "记忆 preference" },
          { type: "kb_document", document_id: "d1", label: "guide.md" },
        ],
      }),
    ).toEqual([
      { event_id: "ev-000009", excerpt: "先列事实" },
      { event_id: "ev-000010", excerpt: "" },
      { event_id: "mem-000011", excerpt: "" },
    ]);
    expect(memorySnapshotItems({ meta: {}, context_refs: [] })).toEqual([]);
  });

  it("maps raw report/stage details to readable labels and keeps unknown values raw", () => {
    const t = (key: string) => `t:${key}`;
    expect(paReportStateKey("ready")).toBe("amy.reportReady");
    expect(paReportStateKey("weird")).toBeNull();
    expect(paReportStateKey(undefined)).toBeNull();
    expect(paReportStateText("ready", t)).toBe("t:amy.reportReady");
    expect(paReportStateText("weird", t)).toBe("weird");
    expect(paReportStateText(undefined, t)).toBe("");
    expect(paStageDetailKey("review")).toBe("amy.stageDetailReview");
    expect(paStageDetailKey("approval")).toBe("amy.stageDetailApproval");
    expect(paStageDetailKey("raw-machine-code")).toBeNull();
    expect(paStageDetailKey("")).toBeNull();
    expect(paStageDetailText("approval", t)).toBe("t:amy.stageDetailApproval");
    expect(paStageDetailText("raw-machine-code", t)).toBe("raw-machine-code");
    expect(paStageDetailText("", t)).toBe("");
  });
});

describe("buildUnderstandingDraftPrompt", () => {
  it("includes only active fresh claims with source and verification metadata", () => {
    const prompt = buildUnderstandingDraftPrompt({
      projectName: "机密项目",
      kindLabel: (kind) => (kind === "domain_rule" ? "领域规则" : kind),
      claims: [
        {
          kind: "domain_rule",
          text: "客户合同要求数据驻留在境内",
          status: "active",
          verification: "verified",
          evidence: [{ type: "file", path: "contract.pdf" }],
        },
        {
          kind: "gotcha",
          text: "候选内容不应进入草稿",
          status: "candidate",
        },
        {
          kind: "gotcha",
          text: "过期理解不应进入草稿",
          status: "active",
          stale: true,
        },
        {
          kind: "invariant",
          text: "所有导出必须带水印",
          status: "active",
          verification: "evidenced",
          evidence: [{ type: "note", note: "会议纪要 3/12" }],
        },
      ],
    });
    expect(prompt).toContain("机密项目");
    expect(prompt).toContain("已确认理解（2 条）");
    expect(prompt).toContain("1. [领域规则] 客户合同要求数据驻留在境内（验证：verified；依据：contract.pdf）");
    expect(prompt).toContain("2. [invariant] 所有导出必须带水印（验证：evidenced；依据：会议纪要 3/12）");
    expect(prompt).not.toContain("候选内容不应进入草稿");
    expect(prompt).not.toContain("过期理解不应进入草稿");
  });

  it("returns null when nothing is active and fresh", () => {
    expect(
      buildUnderstandingDraftPrompt({
        claims: [{ kind: "gotcha", text: "仅候选", status: "candidate" }],
      }),
    ).toBeNull();
    expect(buildUnderstandingDraftPrompt({ claims: [] })).toBeNull();
  });
});

describe("buildProjectSnapshot", () => {
  it("builds a versioned snapshot with only active fresh claims and text state", () => {
    const raw = buildProjectSnapshot({
      projectName: "机密客户项目",
      projectSlug: "client-x",
      brief: "  项目简报正文  ",
      exportedAt: "2026-12-31T00:00:00.000Z",
      claims: [
        {
          kind: "domain_rule",
          text: "交付物带水印",
          status: "active",
          verification: "verified",
          scope: { type: "topic", value: "交付规范" },
          evidence: [{ type: "note", note: "客户邮件 2026-12-20" }],
          updated_at: "2026-12-30T00:00:00Z",
        },
        { kind: "gotcha", text: "候选不应出现", status: "candidate" },
        { kind: "gotcha", text: "过期不应出现", status: "active", stale: true },
      ],
      state: {
        focus: "一期交付",
        decisions: [{ text: "使用水印" }, { text: "  " }],
        open_loops: [{ text: "待确认水印位置" }],
      },
    });
    const parsed = JSON.parse(raw);
    expect(parsed.schema).toBe("ametrine.project_snapshot.v1");
    expect(parsed.exported_at).toBe("2026-12-31T00:00:00.000Z");
    expect(parsed.project).toEqual({ name: "机密客户项目", slug: "client-x" });
    expect(parsed.brief).toBe("项目简报正文");
    expect(parsed.understanding).toHaveLength(1);
    expect(parsed.understanding[0]).toMatchObject({
      kind: "domain_rule",
      text: "交付物带水印",
      verification: "verified",
      evidence: [{ type: "note", note: "客户邮件 2026-12-20" }],
    });
    expect(parsed.state).toEqual({
      focus: "一期交付",
      decisions: ["使用水印"],
      constraints: [],
      open_loops: ["待确认水印位置"],
      next_steps: [],
    });
    expect(raw).not.toContain("候选不应出现");
    expect(raw).not.toContain("过期不应出现");
  });
});

describe("approval risk and receipt helpers", () => {
  it("classifies approval risk conservatively", () => {
    expect(classifyApprovalRisk({ name: "bash", arguments: { command: "rm -rf build" } })).toBe("delete");
    expect(classifyApprovalRisk({ name: "bash", arguments: { command: "curl https://example.com" } })).toBe("network");
    expect(classifyApprovalRisk({ name: "bash", arguments: { command: "ls -la" } })).toBe("read");
    expect(classifyApprovalRisk({ name: "bash", arguments: { command: "python script.py" } })).toBe("exec");
    expect(classifyApprovalRisk({ name: "write_file", arguments: { file_path: "a.txt", content: "x" } })).toBe("write");
    expect(classifyApprovalRisk({ name: "read_file", arguments: { path: "a.txt" } })).toBe("read");
    expect(classifyApprovalRisk({ name: "mystery_tool", arguments: {} })).toBe("unknown");
    expect(classifyApprovalRisk({ name: "bash", arguments: { command: "echo hi > out.txt" } })).toBe("write");
  });

  it("maps receipts and formats response durations", () => {
    expect(attentionReceiptOutcome({ kind: "approval", response: { outcome: "allowed-once" } })).toBe("allowed-once");
    expect(attentionReceiptOutcome({ kind: "approval", response: { outcome: "rejected" } })).toBe("rejected");
    expect(attentionReceiptOutcome({ kind: "question", status: "expired" })).toBe("expired");
    expect(attentionReceiptOutcome({ kind: "question", status: "answered" })).toBe("answered");
    expect(attentionReceiptOutcome({})).toBe("unknown");
    expect(formatResponseSeconds(null)).toBe("—");
    expect(formatResponseSeconds(0.4)).toBe("<1s");
    expect(formatResponseSeconds(42)).toBe("42s");
    expect(formatResponseSeconds(90)).toBe("1.5m");
  });
});
