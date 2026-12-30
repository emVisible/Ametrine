import { describe, expect, it } from "vitest";
import {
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
