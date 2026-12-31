import { describe, expect, it } from "vitest";
import {
  buildUnderstandingDraftPrompt,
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
