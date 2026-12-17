import { describe, expect, it } from "vitest";
import {
  groupTasksByBoard,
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
    expect(paStageKey("needs_you")).toBe("isla.stageNeedsYou");
    expect(paStageKey("unknown")).toBe("isla.stageQueued");
    expect(paStageTone("working")).toBe("accent");
    expect(paStageTone("failed")).toBe("danger");
    expect(paStageTone("review_ready")).toBe("success");
    expect(paAttentionKindKey("approval")).toBe("isla.kindApproval");
    expect(paAttentionKindKey("proactive_candidate")).toBe("isla.kindProactiveCandidate");
  });

  it("maps raw report/stage details to readable labels and keeps unknown values raw", () => {
    const t = (key: string) => `t:${key}`;
    expect(paReportStateKey("ready")).toBe("isla.reportReady");
    expect(paReportStateKey("weird")).toBeNull();
    expect(paReportStateKey(undefined)).toBeNull();
    expect(paReportStateText("ready", t)).toBe("t:isla.reportReady");
    expect(paReportStateText("weird", t)).toBe("weird");
    expect(paReportStateText(undefined, t)).toBe("");
    expect(paStageDetailKey("review")).toBe("isla.stageDetailReview");
    expect(paStageDetailKey("approval")).toBe("isla.stageDetailApproval");
    expect(paStageDetailKey("raw-machine-code")).toBeNull();
    expect(paStageDetailKey("")).toBeNull();
    expect(paStageDetailText("approval", t)).toBe("t:isla.stageDetailApproval");
    expect(paStageDetailText("raw-machine-code", t)).toBe("raw-machine-code");
    expect(paStageDetailText("", t)).toBe("");
  });
});
