// src/api/mobile.ts
// 移动端 PWA 的受限 API 客户端：设备令牌只走 /mobile/*，不接触桌面 JWT 的 useAuthStore。
import { apiClient } from "./client";
import { API_BASE } from "./base";

export class MobileHttpError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "MobileHttpError";
    this.status = status;
  }
}

export class MobileUnauthorizedError extends MobileHttpError {
  constructor(message = "设备未授权或已撤销") {
    super(message, 401);
    this.name = "MobileUnauthorizedError";
  }
}

export interface MobileDeviceInfo {
  id: string;
  name: string;
  created_at?: string | null;
  last_seen_at?: string | null;
  push_subscriptions?: number;
  push_tokens?: number;
}

export interface MobilePairingCode {
  code: string;
  expires_in: number;
  expires_at: string;
  pair_url: string | null;
  qr_svg?: string | null;
}

export interface MobilePushConfig {
  push_enabled: boolean;
  vapid_public_key: string | null;
  reason: string;
  native_push?: {
    provider: string;
    enabled: boolean;
  };
}

export interface MobileDevicesResponse {
  devices: MobileDeviceInfo[];
  push: MobilePushConfig;
  pair_url_configured: boolean;
  pair_base_url?: string;
}

export interface MobilePairResult {
  token: string;
  device: MobileDeviceInfo;
}

export interface MobileUser {
  id: number;
  name: string;
}

export interface MobileMe {
  user: MobileUser;
  device: MobileDeviceInfo;
}

export interface MobileAttention {
  id: string;
  task_id: string;
  kind: string;
  human_action: string;
  options: unknown[];
  status: string;
  created_at?: string | null;
  expires_at?: string | null;
  task_title?: string | null;
  task_stage?: string | null;
  build_session_id?: string | null;
}

export interface MobileReportSummary {
  id?: string | null;
  state: string;
  summary: string;
  next_action?: string | null;
  attention_id?: string | null;
  created_at?: string | null;
}

export interface MobileTaskSummary {
  id: string;
  title: string;
  stage: string;
  stage_detail?: string;
  allowed_actions: string[];
  deliverable_preset?: string | null;
  latest_report: MobileReportSummary | null;
  pending_attention: MobileAttention | null;
  created_at?: string | null;
  updated_at?: string | null;
  ended_at?: string | null;
}

export interface MobilePreflightFinding {
  code: string;
  message: string;
  path?: string;
  line?: number;
  column?: number;
  token?: string;
  evidence_kind?: string;
  expected?: number;
  actual?: number;
}

export interface MobileDeliverableContract {
  preset?: string;
  version?: number;
  min_artifacts?: number;
  required_evidence?: string[];
  scan_placeholders?: boolean;
}

export interface MobilePreflight {
  ok: boolean;
  contract?: MobileDeliverableContract | null;
  findings: MobilePreflightFinding[];
  checked_at?: string | null;
}

export interface MobileEvidence {
  id?: string | null;
  kind?: string | null;
  summary?: string | null;
  hash?: string | null;
  created_at?: string | null;
}

export interface MobileEvent {
  seq?: number;
  type?: string | null;
  created_at?: string | null;
}

export interface MobileTaskDetail extends MobileTaskSummary {
  goal: string;
  acceptance: string[];
  deliverable_contract?: MobileDeliverableContract | null;
  attentions: MobileAttention[];
  events: MobileEvent[];
  evidence: MobileEvidence[];
  preflight: MobilePreflight | null;
}

export interface MobileInbox {
  attentions: MobileAttention[];
  tasks: MobileTaskSummary[];
  generated_at: string;
}

export interface MobileTaskList {
  items: MobileTaskSummary[];
  total: number;
  has_more: boolean;
  limit: number;
  offset: number;
}

export interface MobileControlBody {
  action: "start" | "continue" | "retry" | "stop" | "steer" | "done";
  text?: string;
  request_id?: string;
  meta?: Record<string, unknown>;
}

export interface MobileAttentionRespondBody {
  response?: Record<string, unknown>;
  answers?: unknown[];
  answer?: string;
  option?: string;
  outcome?: string;
}

export interface MobilePushSubscribeBody {
  endpoint: string;
  p256dh: string;
  auth: string;
  locale: string;
}

export interface MobilePushSubscriptionInfo {
  id: string;
  locale: string;
  created_at?: string | null;
  updated_at?: string | null;
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  token?: string;
}

async function readError(response: Response): Promise<MobileHttpError> {
  const raw = await response.text().catch(() => "");
  let message = raw;
  if (raw) {
    try {
      const parsed = JSON.parse(raw) as { message?: unknown; detail?: unknown };
      const text = [parsed.message, parsed.detail].find(
        (value) => typeof value === "string",
      );
      if (text) message = text as string;
    } catch {
      /* 不是 JSON，原样透出 */
    }
  }
  if (response.status === 401) {
    return new MobileUnauthorizedError(message || "设备未授权或已撤销");
  }
  return new MobileHttpError(
    message || `请求失败（${response.status}）`,
    response.status,
  );
}

async function mobileFetch<T>(
  endpoint: string,
  options: RequestOptions = {},
): Promise<T> {
  const { method = "GET", body, token } = options;
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(`${API_BASE}${endpoint}`, {
    method,
    headers,
    body: body !== undefined && method !== "GET" ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    throw await readError(response);
  }
  const result = (await response.json()) as { data: T };
  return result.data;
}

export const mobileAPI = {
  pair: (code: string, deviceName: string) =>
    mobileFetch<MobilePairResult>("/mobile/pair", {
      method: "POST",
      body: { code, device_name: deviceName },
    }),
  me: (token: string) => mobileFetch<MobileMe>("/mobile/me", { token }),
  config: (token: string) =>
    mobileFetch<MobilePushConfig>("/mobile/config", { token }),
  inbox: (token: string) => mobileFetch<MobileInbox>("/mobile/inbox", { token }),
  tasks: (token: string, params: { limit?: number; offset?: number } = {}) => {
    const search = new URLSearchParams();
    if (params.limit != null) search.set("limit", String(params.limit));
    if (params.offset != null) search.set("offset", String(params.offset));
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return mobileFetch<MobileTaskList>(`/mobile/tasks${suffix}`, { token });
  },
  task: (token: string, taskId: string) =>
    mobileFetch<MobileTaskDetail>(
      `/mobile/tasks/${encodeURIComponent(taskId)}`,
      { token },
    ),
  controlTask: (token: string, taskId: string, body: MobileControlBody) =>
    mobileFetch<MobileTaskDetail>(
      `/mobile/tasks/${encodeURIComponent(taskId)}/control`,
      { method: "POST", body, token },
    ),
  respondAttention: (
    token: string,
    attentionId: string,
    body: MobileAttentionRespondBody,
  ) =>
    mobileFetch<MobileAttention>(
      `/mobile/attention/${encodeURIComponent(attentionId)}/respond`,
      { method: "POST", body, token },
    ),
  subscribePush: (token: string, body: MobilePushSubscribeBody) =>
    mobileFetch<MobilePushSubscriptionInfo>("/mobile/push/subscriptions", {
      method: "POST",
      body,
      token,
    }),
  unsubscribePush: (token: string, endpoint: string) =>
    mobileFetch<{ ok: boolean; id: string }>("/mobile/push/subscriptions", {
      method: "DELETE",
      body: { endpoint },
      token,
    }),
  logout: (token: string) =>
    mobileFetch<{ ok: boolean; id: string }>("/mobile/logout", {
      method: "POST",
      token,
    }),
};

/** 桌面设置页的 JWT 管理方法（不用于手机 PWA）。 */
export const mobileAdminAPI = {
  pairingCode: (baseUrl?: string) =>
    apiClient<MobilePairingCode>("/mobile/pairing-codes", {
      method: "POST",
      body: baseUrl && baseUrl.trim() ? { base_url: baseUrl.trim() } : undefined,
    }),
  devices: () => apiClient<MobileDevicesResponse>("/mobile/devices"),
  revokeDevice: (deviceId: string) =>
    apiClient<{ ok: boolean; id: string }>(
      `/mobile/devices/${encodeURIComponent(deviceId)}`,
      { method: "DELETE" },
    ),
};
