import type { MobileDispatchBody, MobileDispatchOptions } from "../api/contracts";
import type { MsgKey } from "../i18n";

export type DispatchApprovalPolicy = "standard" | "strict";

export const DEFAULT_PRESET = "standard";
export const FALLBACK_PRESETS = ["standard", "report", "code_change"] as const;

export type DispatchTargetMode = "auto" | "existing_session" | "new_session";

export interface DispatchDraft {
  goal: string;
  title: string;
  acceptanceText: string;
  projectId: string;
  preset: string;
  approvalPolicy: DispatchApprovalPolicy;
  memoryEventIds?: string[];
  dispatchMode?: DispatchTargetMode;
  sessionId?: string;
}

export function presetLabelKey(preset: string): MsgKey | null {
  switch (preset) {
    case "standard":
      return "dispatch.presetStandard";
    case "report":
      return "dispatch.presetReport";
    case "code_change":
      return "dispatch.presetCode";
    default:
      return null;
  }
}

export function presetLabel(
  preset: string,
  t: (key: MsgKey) => string,
): string {
  const key = presetLabelKey(preset);
  return key ? t(key) : preset;
}

export function approvalLabel(
  policy: DispatchApprovalPolicy,
  t: (key: MsgKey) => string,
): string {
  return policy === "strict"
    ? t("dispatch.approvalStrict")
    : t("dispatch.approvalStandard");
}

/** 预设选项以服务端 options 为权威；读取失败/未返回时只保留默认 standard。 */
export function presetChoices(options?: MobileDispatchOptions | null): string[] {
  const ids: string[] = [];
  for (const item of options?.presets ?? []) {
    const preset = (item?.preset ?? "").trim();
    if (preset && !ids.includes(preset)) ids.push(preset);
  }
  if (!ids.length) {
    const fallback = options?.default_preset?.trim() || DEFAULT_PRESET;
    ids.push(fallback);
  }
  return ids;
}

export function defaultProjectLabel(
  options: MobileDispatchOptions | null | undefined,
  projectId: string,
  fallback: string,
): string {
  const selected =
    projectId || options?.default_workspace_id || "";
  const found = (options?.workspaces ?? []).find((item) => item.id === selected);
  return found?.name || fallback;
}

/** 表单 → POST /api/mobile/tasks 的纯映射：只包含白名单字段，goal 为空返回 null。 */
export function buildDispatchBody(
  draft: DispatchDraft,
  requestId: string,
): MobileDispatchBody | null {
  const goal = draft.goal.trim();
  if (!goal || !requestId.trim()) return null;
  const body: MobileDispatchBody = {
    goal,
    request_id: requestId.trim(),
    deliverable_preset: (draft.preset || DEFAULT_PRESET).trim(),
    approval_policy: draft.approvalPolicy === "strict" ? "strict" : "standard",
  };
  const title = draft.title.trim();
  if (title) body.title = title;
  const projectId = draft.projectId.trim();
  if (projectId) body.project_id = projectId;
  const acceptance = draft.acceptanceText
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  if (acceptance.length) body.acceptance = acceptance;
  const memoryIds = Array.from(
    new Set(
      (draft.memoryEventIds ?? [])
        .map((item) => item.trim())
        .filter((item) => /^ev-\d{6}$/.test(item)),
    ),
  ).slice(0, 6);
  if (memoryIds.length) body.memory_event_ids = memoryIds;
  const mode = draft.dispatchMode;
  if (mode && mode !== "auto") {
    body.dispatch_mode = mode;
    if (mode === "existing_session" && draft.sessionId?.trim()) {
      body.session_id = draft.sessionId.trim();
    }
  }
  return body;
}


export function dispatchTargetSummary(
  options: MobileDispatchOptions | null | undefined,
  projectId: string,
  mode: DispatchTargetMode,
  sessionId: string,
  t: (key: MsgKey) => string,
): string {
  const workspace = (options?.workspaces ?? []).find((item) => item.id === projectId);
  const sessions = workspace?.sessions ?? [];
  const primary = workspace?.primary_session ?? null;
  if (mode === "existing_session") {
    const selected =
      sessions.find((item) => item.id === sessionId) ??
      sessions.find((item) => item.id === primary?.id) ??
      primary ??
      sessions[0] ??
      null;
    return selected
      ? t("dispatch.targetExistingSummary").replace("{session}", selected.title)
      : t("dispatch.targetExistingNone");
  }
  if (mode === "new_session") return t("dispatch.targetNewSummary");
  return primary
    ? t("dispatch.targetAutoSummary").replace("{session}", primary.title)
    : t("dispatch.targetAutoNoSession");
}
