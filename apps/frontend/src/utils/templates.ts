import type { PaTaskTemplate } from "../api/pa";
import type { MsgKey } from "../i18n";

const BUILTIN_TEMPLATE_NAME_KEY: Record<string, MsgKey> = {
  standard: "templates.builtinStandard",
  deep_research: "templates.builtinDeepResearch",
};

/** 内置模板按 id 走 i18n；自定义模板用用户名称。 */
export function templateDisplayName(
  template: Pick<PaTaskTemplate, "id" | "name"> | null | undefined,
  t: (key: MsgKey) => string,
): string {
  if (!template) return "";
  const key = BUILTIN_TEMPLATE_NAME_KEY[template.id];
  return key ? t(key) : template.name;
}

/** 已选模板不存在（被删除）时回退 standard；模板列表尚未加载时保持原值。 */
export function effectiveTemplateId(
  templateId: string,
  templates: Array<{ id: string }>,
): string {
  if (!templateId) return "standard";
  if (templates.length === 0) return templateId;
  return templates.some((item) => item.id === templateId) ? templateId : "standard";
}
