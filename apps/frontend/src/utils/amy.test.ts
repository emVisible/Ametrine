import { describe, expect, it } from "vitest";
import {
  isLegacyAmyWorkbenchTab,
  networkSummary,
  parseAmyTab,
  splitAmyTasks,
  taskNetworkDraft,
  taskNetworkPayload,
  taskNetworkValid,
  toTaskNetworkChoice,
} from "./amy";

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

  it("builds task network drafts, payloads and validation", () => {
    expect(toTaskNetworkChoice("full")).toBe("full");
    expect(toTaskNetworkChoice("allowlist")).toBe("allowlist");
    expect(toTaskNetworkChoice("raw")).toBe("inherit");

    expect(taskNetworkDraft(null)).toEqual({ choice: "inherit", hostsText: "" });
    expect(
      taskNetworkDraft({ mode: "allowlist", hosts: ["a.com", "b.com"] }),
    ).toEqual({ choice: "allowlist", hostsText: "a.com\nb.com" });

    expect(taskNetworkPayload("inherit", "ignored")).toBeNull();
    expect(taskNetworkPayload("off", "ignored")).toEqual({ mode: "off", hosts: [] });
    expect(taskNetworkPayload("full", "ignored")).toEqual({ mode: "full", hosts: [] });
    expect(taskNetworkPayload("allowlist", " A.com\n\na.com, b.example:443")).toEqual({
      mode: "allowlist",
      hosts: ["a.com", "b.example:443"],
    });

    expect(taskNetworkValid("allowlist", "  \n ")).toBe(false);
    expect(taskNetworkValid("allowlist", "a.com")).toBe(true);
    expect(taskNetworkValid("full", "")).toBe(true);
    expect(taskNetworkValid("inherit", "")).toBe(true);
  });

  it("summarizes project and task network modes", () => {
    const t = (key: string, vars?: Record<string, string | number>) =>
      vars?.hosts ? `${key}:${vars.hosts}` : key;
    expect(networkSummary(null, t)).toBe("amy.netOff");
    expect(networkSummary({ mode: "off", hosts: ["stale.example"] }, t)).toBe(
      "amy.netOff",
    );
    expect(networkSummary({ mode: "full", hosts: [] }, t)).toBe("amy.netFull");
    expect(
      networkSummary({ mode: "allowlist", hosts: ["a.com", "b.com"] }, t),
    ).toBe("amy.netAllowlistValue:a.com, b.com");
    expect(networkSummary({ mode: "allowlist", hosts: [] }, t)).toBe("amy.netOff");
  });
});
