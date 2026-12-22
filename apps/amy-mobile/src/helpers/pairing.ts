import type { MsgKey } from "../i18n";

const CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

function isPrivateDevHost(hostname: string): boolean {
  const host = hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (host === "localhost" || host === "127.0.0.1" || host === "::1") return true;
  if (host.startsWith("10.") || host.startsWith("192.168.")) return true;
  const match = /^172\.(\d{1,3})\./.exec(host);
  if (match) {
    const part = Number(match[1]);
    return part >= 16 && part <= 31;
  }
  return false;
}

export type BaseUrlResult =
  | { ok: true; value: string }
  | { ok: false; reason: "empty" | "invalid" | "insecure" };

/** 规范化并校验 Ametrine 地址：HTTPS；仅本机/私有网段允许 HTTP 供开发调试。 */
export function normalizeBaseUrl(raw: string): BaseUrlResult {
  const text = (raw || "").trim().replace(/\/+$/, "");
  if (!text) return { ok: false, reason: "empty" };
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return { ok: false, reason: "invalid" };
  }
  if (url.username || url.password || url.search || url.hash) {
    return { ok: false, reason: "invalid" };
  }
  if (url.protocol === "https:") {
    if (!url.hostname) return { ok: false, reason: "invalid" };
  } else if (url.protocol === "http:") {
    if (!isPrivateDevHost(url.hostname)) return { ok: false, reason: "insecure" };
  } else {
    return { ok: false, reason: "insecure" };
  }
  const path = url.pathname.replace(/\/+$/, "");
  return { ok: true, value: `${url.origin}${path}` };
}

export function normalizePairingCode(raw: string): string {
  return (raw || "").trim().toUpperCase().replace(/[-\s]/g, "");
}

export function isValidPairingCode(raw: string): boolean {
  const code = normalizePairingCode(raw);
  return (
    code.length === 10 && [...code].every((ch) => CODE_ALPHABET.includes(ch))
  );
}

export interface ParsedPairingQr {
  baseUrl: string;
  code: string;
}

/** 解析桌面设置页二维码里的配对链接：<base>/m/pair?code=XXXXX-XXXXX。 */
export function parsePairingQr(raw: string): ParsedPairingQr | null {
  const text = (raw || "").trim();
  if (!text) return null;
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (!/\/m\/pair\/?$/.test(url.pathname)) return null;
  const code = url.searchParams.get("code") || "";
  if (!isValidPairingCode(code)) return null;
  const basePath = url.pathname.replace(/\/m\/pair\/?$/, "");
  const base = normalizeBaseUrl(`${url.origin}${basePath}`);
  if (!base.ok) return null;
  return { baseUrl: base.value, code: code.trim() };
}

export function formatLocalTime(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString();
}

export interface NormalizedOption {
  value: string;
  label: string;
}

export function attentionOptions(options: unknown[] | undefined): NormalizedOption[] {
  const out: NormalizedOption[] = [];
  for (const raw of options || []) {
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
        typeof item.label === "string" && item.label.trim() ? item.label : value;
      out.push({ value, label });
    }
  }
  return out;
}

export function attentionKindKey(kind: string | null | undefined): MsgKey {
  switch (kind || "") {
    case "question":
      return "attention.kindQuestion";
    case "approval":
      return "attention.kindApproval";
    case "review":
      return "attention.kindReview";
    case "blocked":
      return "attention.kindBlocked";
    case "failed":
      return "attention.kindFailed";
    case "proactive_candidate":
      return "attention.kindProactive";
    default:
      return "attention.kindGeneric";
  }
}

export const CONTROL_ACTIONS = ["continue", "retry", "stop", "steer", "done"] as const;
export type ControlAction = (typeof CONTROL_ACTIONS)[number];

export function isControlAction(value: string): value is ControlAction {
  return (CONTROL_ACTIONS as readonly string[]).includes(value);
}

export function stageKey(stage: string | null | undefined): MsgKey {
  switch (stage || "") {
    case "queued":
      return "stage.queued";
    case "needs_you":
      return "stage.needsYou";
    case "review_ready":
      return "stage.reviewReady";
    case "done":
      return "stage.done";
    case "failed":
      return "stage.failed";
    case "blocked":
      return "stage.blocked";
    case "interrupted":
      return "stage.interrupted";
    case "cancelled":
      return "stage.cancelled";
    default:
      return "stage.working";
  }
}

export type StageTone = "neutral" | "accent" | "warning" | "danger" | "success";

export function stageTone(stage: string | null | undefined): StageTone {
  switch (stage || "") {
    case "review_ready":
    case "done":
      return "success";
    case "needs_you":
    case "blocked":
    case "interrupted":
      return "warning";
    case "failed":
      return "danger";
    case "working":
    case "queued":
      return "accent";
    default:
      return "neutral";
  }
}

export function reportStateKey(state: string | null | undefined): MsgKey | null {
  switch (state || "") {
    case "ready":
      return "report.ready";
    case "progress":
      return "report.progress";
    case "waiting":
      return "report.waiting";
    case "blocked":
      return "report.blocked";
    case "failed":
      return "report.failed";
    case "dropped":
      return "report.dropped";
    default:
      return null;
  }
}

/** 通知载荷 → App 内部路由（纯函数，供推送点击/冷启动与测试共用）。 */
export function resolveNotificationRoute(
  data: Record<string, unknown> | null | undefined,
): string {
  const attentionId =
    typeof data?.attention_id === "string" && data.attention_id
      ? data.attention_id
      : null;
  if (attentionId) {
    return `/(tabs)?attention=${encodeURIComponent(attentionId)}`;
  }
  const taskId =
    typeof data?.task_id === "string" && data.task_id ? data.task_id : null;
  if (taskId) return `/task/${encodeURIComponent(taskId)}`;
  return "/(tabs)";
}
