// src/utils/buildModels.ts
// Build 模型/推理强度与管理员 build 绑定参数的纯判断，集中在这里才有单测可钉。
import type { BuildModelMetadata, BuildModelOption } from "../api/build";

export function selectedBuildModel(
  sessionModel: string | undefined,
  models: BuildModelOption[],
): string {
  if (sessionModel && models.some((model) => model.id === sessionModel)) {
    return sessionModel;
  }
  return models.find((model) => model.is_primary)?.id ?? models[0]?.id ?? "";
}

export function buildEffortOptions(efforts: string[] | undefined): string[] {
  const base =
    efforts && efforts.length
      ? efforts
      : ["", "minimal", "low", "medium", "high"];
  return base.includes("") ? base : ["", ...base];
}

export function buildModelMetaLabel(
  meta?: Partial<BuildModelMetadata> | null,
): string {
  if (!meta) return "—";
  const bits: string[] = [];
  if (meta.context_window) bits.push(`${meta.context_window} ctx`);
  if (meta.max_tokens) bits.push(`${meta.max_tokens} out`);
  if (meta.vision) bits.push("vision");
  if (meta.reasoning) bits.push("reasoning");
  return bits.join(" · ") || "—";
}

export function buildModelOptionLabel(model: BuildModelOption): string {
  const bits = [model.id];
  if (model.provider_name) bits.push(model.provider_name);
  const meta = buildModelMetaLabel(model.metadata);
  if (meta !== "—") bits.push(meta);
  if (model.degraded) bits.push("degraded");
  return bits.join(" · ");
}

export function formatBuildBindingParams(
  params?: Record<string, unknown> | null,
): string {
  if (!params || Object.keys(params).length === 0) return "";
  return JSON.stringify(params, null, 2);
}

export function parseBuildBindingParams(
  text: string,
):
  | { ok: true; value: Record<string, unknown> }
  | { ok: false; code: "invalidJson" | "notObject" } {
  const trimmed = text.trim();
  if (!trimmed) return { ok: true, value: {} };
  try {
    const parsed = JSON.parse(trimmed);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ok: false, code: "notObject" };
    }
    return { ok: true, value: parsed as Record<string, unknown> };
  } catch {
    return { ok: false, code: "invalidJson" };
  }
}
