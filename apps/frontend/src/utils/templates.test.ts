import { describe, expect, it } from "vitest";
import { translate } from "../i18n";
import { effectiveTemplateId, templateDisplayName } from "./templates";

const zh = (key: Parameters<typeof translate>[1]) => translate("zh-CN", key);
const en = (key: Parameters<typeof translate>[1]) => translate("en", key);

describe("templateDisplayName", () => {
  it("localizes builtin templates in both languages regardless of server name", () => {
    const standard = { id: "standard", name: "标准任务" };
    const research = { id: "deep_research", name: "深度研究" };
    expect(templateDisplayName(standard, zh)).toBe("标准任务");
    expect(templateDisplayName(standard, en)).toBe("Standard task");
    expect(templateDisplayName(research, zh)).toBe("深度研究");
    expect(templateDisplayName(research, en)).toBe("Deep research");
  });

  it("keeps custom template names and handles missing values", () => {
    expect(templateDisplayName({ id: "tpl-1", name: "周报整理" }, en)).toBe("周报整理");
    expect(templateDisplayName(null, en)).toBe("");
  });
});

describe("effectiveTemplateId", () => {
  it("falls back to standard when the selected template was deleted", () => {
    expect(effectiveTemplateId("tpl-deleted", [{ id: "standard" }, { id: "tpl-1" }])).toBe("standard");
    expect(effectiveTemplateId("tpl-1", [{ id: "standard" }, { id: "tpl-1" }])).toBe("tpl-1");
  });

  it("keeps the id while the template list has not loaded yet", () => {
    expect(effectiveTemplateId("tpl-1", [])).toBe("tpl-1");
    expect(effectiveTemplateId("", [{ id: "standard" }])).toBe("standard");
  });
});
