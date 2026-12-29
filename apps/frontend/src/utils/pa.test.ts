import { describe, expect, it } from "vitest";
import {
  DEFAULT_TASK_ACCEPTANCE,
  buildTaskCreateSpec,
  groupTasksByBoard,
  memoryRecallKey,
  memoryRecallRefs,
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

  it("rejects an empty goal and maps workbench create form defaults safely", () => {
    expect(
      buildTaskCreateSpec({
        goal: "   \n ",
        title: "",
        acceptanceText: "",
        projectId: "",
        preset: "standard",
        approvalPolicy: "standard",
      }),
    ).toBeNull();

    const defaults = buildTaskCreateSpec({
      goal: "  只填目标  ",
      title: "  ",
      acceptanceText: " \n ",
      projectId: "",
      preset: "",
      approvalPolicy: "standard",
    });
    expect(defaults).toMatchObject({
      goal: "只填目标",
      title: null,
      acceptance: DEFAULT_TASK_ACCEPTANCE,
      origin: { source: "workbench" },
      project_ref: {},
      context_refs: [],
      capability_profile: "full",
      model_binding: "build",
      budget: {},
      approval_policy: "standard",
      deliverable_preset: "standard",
    });
    expect("network" in (defaults ?? {})).toBe(false);
  });

  it("maps title, acceptance lines, project, preset and strict approval", () => {
    const spec = buildTaskCreateSpec({
      goal: "调研 X\n输出对比报告",
      title: " X 调研 ",
      acceptanceText: "列出三个方案\n\n给出结论与出处",
      projectId: "p1",
      preset: "report",
      approvalPolicy: "strict",
    });
    expect(spec).toMatchObject({
      goal: "调研 X\n输出对比报告",
      title: "X 调研",
      acceptance: ["列出三个方案", "给出结论与出处"],
      origin: { source: "workbench" },
      project_ref: { project_id: "p1" },
      approval_policy: "strict",
      deliverable_preset: "report",
    });
  });

  it("carries only selected recalled memories into the workbench spec", () => {
    const items = [
      { event_id: "ev-000007", excerpt: "回答先给结论再解释" },
      { event_id: "ev-000008", excerpt: "不要用 pnpm" },
    ];
    expect(memoryRecallRefs(items)).toEqual([
      { type: "personal_quote", event_id: "ev-000007", label: "回答先给结论再解释" },
      { type: "personal_quote", event_id: "ev-000008", label: "不要用 pnpm" },
    ]);
    const selected = memoryRecallRefs(items, ["ev-000008"]);
    expect(selected.map((ref) => ref.event_id)).toEqual(["ev-000007"]);
    const spec = buildTaskCreateSpec({
      goal: "按我的偏好整理报告",
      title: "",
      acceptanceText: "",
      projectId: "p1",
      preset: "report",
      approvalPolicy: "standard",
      contextRefs: selected,
    });
    expect(spec?.context_refs).toEqual(selected);
    expect("network" in (spec ?? {})).toBe(false);
  });

  it("uses memory_item refs for Memory Core recall items and keeps legacy quotes", () => {
    const items = [
      {
        event_id: "msg-source-1",
        memory_id: "mem-abc123",
        excerpt: "回答先给结论再解释",
      },
      { event_id: "ev-000008", excerpt: "不要用 pnpm" },
    ];
    expect(memoryRecallKey(items[0]!)).toBe("mem-abc123");
    expect(memoryRecallKey(items[1]!)).toBe("ev-000008");
    expect(memoryRecallRefs(items)).toEqual([
      { type: "memory_item", memory_id: "mem-abc123", label: "回答先给结论再解释" },
      { type: "personal_quote", event_id: "ev-000008", label: "不要用 pnpm" },
    ]);
    expect(memoryRecallRefs(items, ["mem-abc123"])).toEqual([
      { type: "personal_quote", event_id: "ev-000008", label: "不要用 pnpm" },
    ]);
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
