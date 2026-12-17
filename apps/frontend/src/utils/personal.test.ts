import { describe, expect, it } from "vitest";
import { PERSONAL_TABS, parsePersonalTab } from "./personal";

describe("personal tab query", () => {
  it("accepts known tabs and falls back to today", () => {
    expect(parsePersonalTab("memory")).toBe("memory");
    expect(parsePersonalTab("timeline")).toBe("timeline");
    expect(parsePersonalTab("lineage")).toBe("lineage");
    expect(parsePersonalTab("system")).toBe("system");
    expect(parsePersonalTab(null)).toBe("today");
    expect(parsePersonalTab("unknown")).toBe("today");
    expect(PERSONAL_TABS).toHaveLength(5);
  });
});
