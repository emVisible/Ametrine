import { describe, expect, it } from "vitest";
import {
  buildIslaBrief,
  islaBriefFocus,
  parseIslaTab,
  splitIslaTasks,
} from "./isla";

describe("Isla layout utils", () => {
  it("splits finished tasks from active ones", () => {
    const result = splitIslaTasks([
      { id: "a", stage: "working" },
      { id: "b", stage: "done" },
      { id: "c", stage: "needs_you" },
      { id: "d", stage: "cancelled" },
    ]);
    expect(result.active.map((t) => t.id)).toEqual(["a", "c"]);
    expect(result.ended.map((t) => t.id)).toEqual(["b", "d"]);
  });

  it("builds brief counts from attention, running tasks and candidates", () => {
    const counts = buildIslaBrief(
      [
        { stage: "queued" },
        { stage: "working" },
        { stage: "needs_you" },
        { stage: "done" },
      ],
      2,
      3,
    );
    expect(counts).toEqual({ pending: 2, active: 2, candidates: 3 });
  });

  it("orders the brief summary by attention priority", () => {
    expect(
      islaBriefFocus({ pending: 2, active: 1, candidates: 1 }),
    ).toBe("pending");
    expect(
      islaBriefFocus({ pending: 0, active: 1, candidates: 1 }),
    ).toBe("active");
    expect(
      islaBriefFocus({ pending: 0, active: 0, candidates: 1 }),
    ).toBe("candidates");
    expect(
      islaBriefFocus({ pending: 0, active: 0, candidates: 0 }),
    ).toBe("quiet");
  });

  it("parses Isla tabs and keeps legacy personal tabs working", () => {
    expect(parseIslaTab("memory")).toBe("memory");
    expect(parseIslaTab("timeline")).toBe("timeline");
    expect(parseIslaTab("lineage")).toBe("lineage");
    expect(parseIslaTab("workbench")).toBe("workbench");
    expect(parseIslaTab("system")).toBe("system");
    expect(parseIslaTab("workflow")).toBe("workflow");
    expect(parseIslaTab("today")).toBe("memory");
    expect(parseIslaTab(null)).toBe("workflow");
    expect(parseIslaTab("unknown")).toBe("workflow");
  });
});
