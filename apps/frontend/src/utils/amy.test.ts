import { describe, expect, it } from "vitest";
import { isLegacyAmyWorkbenchTab, parseAmyTab, splitAmyTasks } from "./amy";

describe("Amy layout utils", () => {
  it("splits finished tasks from active ones", () => {
    const result = splitAmyTasks([
      { id: "a", stage: "working" },
      { id: "b", stage: "done" },
      { id: "c", stage: "needs_you" },
      { id: "d", stage: "cancelled" },
    ]);
    expect(result.active.map((t) => t.id)).toEqual(["a", "c"]);
    expect(result.ended.map((t) => t.id)).toEqual(["b", "d"]);
  });

  it("parses Amy tabs and keeps legacy personal tabs working", () => {
    expect(parseAmyTab("memory")).toBe("memory");
    expect(parseAmyTab("timeline")).toBe("timeline");
    expect(parseAmyTab("lineage")).toBe("lineage");
    expect(parseAmyTab("system")).toBe("system");
    expect(parseAmyTab("workflow")).toBe("workflow");
    expect(parseAmyTab("today")).toBe("memory");
    expect(parseAmyTab(null)).toBe("workflow");
    expect(parseAmyTab("unknown")).toBe("workflow");
    // 工作台已迁往概览：旧 ?tab=workbench 不再作为 Amy 视图，由专门的重定向函数识别。
    expect(parseAmyTab("workbench")).toBe("workflow");
    expect(isLegacyAmyWorkbenchTab("workbench")).toBe(true);
    expect(isLegacyAmyWorkbenchTab("memory")).toBe(false);
    expect(isLegacyAmyWorkbenchTab(null)).toBe(false);
  });

});
