import {
  approvalLabel,
  buildDispatchBody,
  defaultProjectLabel,
  presetChoices,
  presetLabel,
  type DispatchDraft,
} from "../helpers/dispatch";
import { translate } from "../i18n";
import type { MobileDispatchOptions } from "../api/contracts";

const t = (key: Parameters<typeof translate>[1]) => translate("zh", key);

const options: MobileDispatchOptions = {
  workspaces: [
    { id: "w1", name: "Mobile Repo" },
    { id: "w2", name: "Docs" },
  ],
  default_workspace_id: "w2",
  presets: [
    {
      preset: "standard",
      version: 1,
      min_artifacts: 0,
      required_evidence: [],
      scan_placeholders: false,
    },
    {
      preset: "report",
      version: 1,
      min_artifacts: 1,
      required_evidence: [],
      scan_placeholders: true,
    },
    {
      preset: "code_change",
      version: 1,
      min_artifacts: 0,
      required_evidence: ["test"],
      scan_placeholders: false,
    },
  ],
  default_preset: "standard",
};

function draft(overrides: Partial<DispatchDraft> = {}): DispatchDraft {
  return {
    goal: "  写一份对比报告  ",
    title: "",
    acceptanceText: "完成用户目标并回报结果\n说明验证方式与产出",
    projectId: "w2",
    preset: "report",
    approvalPolicy: "standard",
    ...overrides,
  };
}

describe("mobile dispatch helpers", () => {
  it("maps preset labels and approval labels with raw fallback", () => {
    expect(presetLabel("standard", t)).toBe("标准");
    expect(presetLabel("report", t)).toBe("报告 / 文档");
    expect(presetLabel("code_change", t)).toBe("代码改动");
    expect(presetLabel("custom", t)).toBe("custom");
    expect(approvalLabel("standard", t)).toBe("标准审批");
    expect(approvalLabel("strict", t)).toBe("严格审批");
  });

  it("uses backend presets and falls back to the default preset only when absent", () => {
    expect(presetChoices(options)).toEqual(["standard", "report", "code_change"]);
    expect(
      presetChoices({
        ...options,
        presets: [...options.presets, { ...options.presets[0]!, preset: "report" }],
      }),
    ).toEqual(["standard", "report", "code_change"]);
    expect(presetChoices(null)).toEqual(["standard"]);
    expect(
      presetChoices({ ...options, presets: [], default_preset: "report" }),
    ).toEqual(["report"]);
  });

  it("labels the default project without inventing path data", () => {
    expect(defaultProjectLabel(options, "", "默认项目")).toBe("Docs");
    expect(defaultProjectLabel(options, "w1", "默认项目")).toBe("Mobile Repo");
    expect(defaultProjectLabel(options, "missing", "默认项目")).toBe("默认项目");
    expect(defaultProjectLabel(null, "", "默认项目")).toBe("默认项目");
  });

  it("builds a whitelist-only dispatch body and rejects an empty goal", () => {
    expect(buildDispatchBody(draft({ goal: "   " }), "req-123456")).toBeNull();
    expect(buildDispatchBody(draft(), "")).toBeNull();

    const body = buildDispatchBody(
      draft({
        title: "  报告标题  ",
        acceptanceText: "  第一条\n\n 第二条  ",
        approvalPolicy: "strict",
      }),
      " req-123456 ",
    );
    expect(body).toEqual({
      goal: "写一份对比报告",
      request_id: "req-123456",
      title: "报告标题",
      project_id: "w2",
      acceptance: ["第一条", "第二条"],
      deliverable_preset: "report",
      approval_policy: "strict",
    });
    expect(body && "network" in body).toBe(false);
    expect(body && "context_refs" in body).toBe(false);
    expect(body && "capability_profile" in body).toBe(false);
  });

  it("omits optional fields when empty and lets the server apply defaults", () => {
    const body = buildDispatchBody(
      draft({
        title: "",
        projectId: "",
        acceptanceText: " \n ",
        preset: "",
      }),
      "req-abcdefgh",
    );
    expect(body).toEqual({
      goal: "写一份对比报告",
      request_id: "req-abcdefgh",
      deliverable_preset: "standard",
      approval_policy: "standard",
    });
  });

  it("adds only valid deduped memory_event_ids and never generic context_refs", () => {
    const body = buildDispatchBody(
      draft({
        memoryEventIds: [" ev-000007 ", "ev-000007", "bad", "ev-000008"],
      }),
      "req-memory-1234",
    );
    expect(body?.memory_event_ids).toEqual(["ev-000007", "ev-000008"]);
    expect(body).not.toHaveProperty("context_refs");

    const none = buildDispatchBody(
      draft({ memoryEventIds: ["bad", ""] }),
      "req-memory-1234",
    );
    expect(none).not.toHaveProperty("memory_event_ids");

    const capped = buildDispatchBody(
      draft({
        memoryEventIds: Array.from(
          { length: 8 },
          (_, index) => `ev-${String(index + 1).padStart(6, "0")}`,
        ),
      }),
      "req-memory-1234",
    );
    expect(capped?.memory_event_ids).toHaveLength(6);
  });
});
