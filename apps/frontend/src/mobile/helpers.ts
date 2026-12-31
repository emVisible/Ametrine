// src/mobile/helpers.ts
// 移动收件箱的纯展示/计算逻辑：便于单测，避免把格式化塞进组件。
import type { MsgKey } from "../i18n";
import type { MobileAttention } from "../api/mobile";
import { paReportStateKey, paStageKey } from "../utils/pa";

export const MOBILE_CONTROL_ACTIONS = [
  "start",
  "continue",
  "retry",
  "stop",
  "steer",
  "done",
] as const;

export type MobileControlAction = (typeof MOBILE_CONTROL_ACTIONS)[number];

export function isMobileControlAction(action: string): action is MobileControlAction {
  return (MOBILE_CONTROL_ACTIONS as readonly string[]).includes(action);
}

export function defaultDeviceName(userAgent?: string | null): string {
  const ua = userAgent || "";
  if (/iPad/i.test(ua)) return "iPad";
  if (/iPhone/i.test(ua)) return "iPhone";
  if (/Android/i.test(ua)) return "Android";
  return "";
}

export function formatCountdown(
  expiresAt: string | null | undefined,
  nowMs: number = Date.now(),
): string {
  if (!expiresAt) return "00:00";
  const deadline = new Date(expiresAt).getTime();
  if (!Number.isFinite(deadline)) return "00:00";
  const remaining = Math.max(0, Math.floor((deadline - nowMs) / 1000));
  const minutes = Math.floor(remaining / 60);
  const seconds = remaining % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

export function formatLocalTime(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString();
}

export interface NormalizedAttentionOption {
  value: string;
  label: string;
}

export function attentionOptions(attention: Pick<MobileAttention, "options">): NormalizedAttentionOption[] {
  const out: NormalizedAttentionOption[] = [];
  for (const raw of attention.options || []) {
    if (typeof raw === "string" || typeof raw === "number") {
      const value = String(raw);
      out.push({ value, label: value });
      continue;
    }
    if (raw && typeof raw === "object") {
      const item = raw as Record<string, unknown>;
      const rawValue = item.value ?? item.id ?? item.label;
      if (rawValue == null) continue;
      const value = String(rawValue);
      const label =
        typeof item.label === "string" && item.label.trim()
          ? item.label
          : value;
      out.push({ value, label });
    }
  }
  return out;
}

export function attentionKindKey(kind: string | null | undefined): MsgKey {
  switch (kind || "") {
    case "question":
      return "mobile.kindQuestion";
    case "approval":
      return "mobile.kindApproval";
    case "review":
      return "mobile.kindReview";
    case "blocked":
      return "mobile.kindBlocked";
    case "failed":
      return "mobile.kindFailed";
    case "proactive_candidate":
      return "mobile.kindProactive";
    default:
      return "mobile.kindGeneric";
  }
}

export function controlActionKey(action: string): MsgKey {
  switch (action) {
    case "start":
      return "mobile.actionStart";
    case "continue":
      return "mobile.actionContinue";
    case "retry":
      return "mobile.actionRetry";
    case "stop":
      return "mobile.actionStop";
    case "steer":
      return "mobile.actionSteer";
    case "done":
      return "mobile.actionDone";
    default:
      return "mobile.kindGeneric";
  }
}

export function stageKeyFor(stage: string | null | undefined): MsgKey {
  return paStageKey(stage || "");
}

export function reportStateKeyFor(state: string | null | undefined): MsgKey | null {
  return paReportStateKey(state || undefined);
}
