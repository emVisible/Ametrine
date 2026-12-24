import { apiClient } from "./client";
import type { BuildCapabilities, BuildContextRef } from "./build";
import type { PersonalLedgerRow } from "./personal";

export type PaNetworkMode = "off" | "allowlist" | "full";

export interface PaTaskNetwork {
  mode: PaNetworkMode;
  hosts: string[];
}

export interface PaTaskReport {
  id: string;
  task_id: string;
  run_id: string | null;
  state: "progress" | "waiting" | "ready" | "blocked" | "failed" | "dropped" | string;
  summary: string;
  evidence: Record<string, unknown>;
  attention_id: string | null;
  usage: Record<string, unknown>;
  next_action: string | null;
  source: string;
  created_at: string;
}

export interface PaAttention {
  id: string;
  task_id: string;
  user_id: number;
  kind: "question" | "approval" | "review" | "blocked" | "failed" | "proactive_candidate" | string;
  human_action: string;
  details: Record<string, unknown>;
  options: unknown[];
  status: "pending" | "answered" | "expired" | "cancelled" | string;
  reply_to: string | null;
  response: Record<string, unknown> | null;
  expires_at: string | null;
  created_at: string;
  answered_at: string | null;
  task_title?: string;
  task_stage?: string;
  build_session_id?: string | null;
}

export interface PaDeliverableContract {
  preset: string;
  version: number;
  min_artifacts: number;
  required_evidence: string[];
  scan_placeholders: boolean;
}

export interface PaPreflightFinding {
  code: string;
  message: string;
  path?: string;
  line?: number;
  column?: number;
  token?: string;
  evidence_kind?: string;
  expected?: number;
  actual?: number;
  expected_sha256?: string;
  sha256?: string;
}

export interface PaPreflight {
  ok: boolean;
  contract: PaDeliverableContract;
  findings: PaPreflightFinding[];
  checked_at: string;
}

export interface PaTaskSpec {
  title?: string | null;
  goal: string;
  acceptance: string[];
  origin: Record<string, unknown>;
  project_ref: Record<string, unknown>;
  context_refs: BuildContextRef[];
  capability_profile: "full";
  model_binding: "build";
  network?: PaTaskNetwork | null;
  budget: Record<string, unknown>;
  approval_policy: "standard" | "strict";
  proactive?: Record<string, unknown> | null;
  deliverable_preset?: string | null;
  task_profile?: "standard" | "deep_research";
}

export interface PaTask {
  id: string;
  title: string;
  goal: string;
  acceptance: string[];
  origin: Record<string, unknown>;
  project_ref: Record<string, unknown>;
  context_refs: BuildContextRef[];
  deliverable_contract?: PaDeliverableContract | null;
  deliverable_preset?: string | null;
  preflight?: PaPreflight | null;
  context_truncated?: boolean;
  capability_profile: string;
  model_binding: string;
  network?: PaTaskNetwork | null;
  budget: Record<string, unknown>;
  approval_policy: string;
  proactive: Record<string, unknown> | null;
  stage: string;
  stage_detail: string;
  allowed_actions: string[];
  build_session_id: string | null;
  build_session_status: string | null;
  prompt_revision?: number | null;
  latest_report: PaTaskReport | null;
  pending_attention: PaAttention | null;
  created_at: string;
  updated_at: string;
  ended_at: string | null;
  meta: Record<string, unknown>;
  reports?: PaTaskReport[];
  attentions?: PaAttention[];
  events?: PaTaskEvent[];
  inputs?: unknown[];
  evidence?: PaTaskEvidence[];
}

export interface PaTaskEvent {
  id: number;
  seq: number;
  type: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface PaTaskEvidence {
  id: string;
  task_id: string;
  run_id: string | null;
  kind: string;
  ref: string | null;
  hash: string | null;
  summary: string | null;
  meta: Record<string, unknown>;
  created_at: string;
}

export interface MemoryRecallItem {
  event_id: string;
  excerpt: string;
  kind?: string;
  phase?: string;
  reasons?: string[];
  date?: string;
}

export interface MemoryRecallResult {
  items: MemoryRecallItem[];
  count: number;
}

export interface PaTaskList {
  items: PaTask[];
  total: number;
  has_more: boolean;
  limit: number;
  offset: number;
}

export interface PaTaskTimeline {
  task: PaTask;
  events: PaTaskEvent[];
  has_more: boolean;
}

export interface PaAttentionList {
  items: PaAttention[];
  total: number;
}

export interface PaNotification {
  id: string;
  task_id: string | null;
  attention_id: string | null;
  kind: string;
  dedupe_key: string;
  status: string;
  title: string;
  body: string;
  payload: Record<string, unknown>;
  created_at: string;
  sent_at: string | null;
}

export interface PaNotificationList {
  items: PaNotification[];
  total: number;
}

export interface PaProposeResult {
  spec: PaTaskSpec;
  project: {
    id: string;
    name: string;
    root_path: string;
    capabilities?: BuildCapabilities;
  };
}

export interface PaAttentionRespond {
  response?: Record<string, unknown>;
  answers?: Record<string, unknown>[];
  answer?: string;
  option?: string;
  outcome?: string;
}

export interface PaPolicy {
  id?: string;
  version: number;
  allowed: Record<string, unknown>;
  rules: Record<string, unknown>[];
  accept_mode: "observe" | "auto" | string;
  active: boolean;
  note: string;
  created_by: number | null;
  created_at: string | null;
}

export interface PaSource {
  id: string;
  kind: string;
  title: string;
  config: Record<string, unknown>;
  status: string;
  health: Record<string, unknown>;
  cursor: Record<string, unknown>;
  last_polled_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface PaTrigger {
  id: string;
  source_id: string | null;
  kind: string;
  title: string;
  text: string;
  actor: string;
  refs: unknown[];
  meta: Record<string, unknown>;
  cursor: string | null;
  status: string;
  policy_version: number | null;
  task_id: string | null;
  created_at: string;
  updated_at: string;
  processed_at: string | null;
}

export interface PaTriggerList {
  items: PaTrigger[];
  total: number;
  has_more: boolean;
  limit: number;
  offset: number;
}

export interface PaHealthItem {
  key: string;
  status: "ready" | "warning" | "error" | "setup" | string;
  detail: string;
  fix: string;
  actionable: string;
}

export interface PaHealth {
  status: "ok" | "degraded" | "error" | string;
  items: PaHealthItem[];
  generated_at: string;
}

export interface PaEffect {
  id: string;
  user_id: number;
  task_id: string | null;
  kind: string;
  dedupe_key: string;
  payload: Record<string, unknown>;
  status: string;
  attempts: number;
  max_attempts: number;
  available_at: string;
  last_error: string | null;
  created_at: string;
  finished_at: string | null;
}

export const paAPI = {
  listTasks: (params: { stage?: string; project_id?: string; q?: string; limit?: number; offset?: number } = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") search.set(key, String(value));
    }
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<PaTaskList>(`/pa/tasks${suffix}`);
  },
  getTask: (id: string) => apiClient<PaTask>(`/pa/tasks/${id}`),
  recallMemory: (q: string, limit = 5) => {
    const search = new URLSearchParams({ q, limit: String(limit) });
    return apiClient<MemoryRecallResult>(`/pa/memory/recall?${search.toString()}`);
  },
  createTask: (spec: Partial<PaTaskSpec> & { goal: string }) =>
    apiClient<PaTask>("/pa/tasks", { method: "POST", body: spec }),
  controlTask: (
    id: string,
    body: {
      action: "continue" | "retry" | "stop" | "steer" | "done";
      text?: string;
      request_id?: string;
      meta?: Record<string, unknown>;
    },
  ) =>
    apiClient<PaTask>(`/pa/tasks/${id}/control`, {
      method: "POST",
      body,
    }),
  enqueueInput: (
    id: string,
    body: { text: string; kind?: string; request_id?: string },
  ) =>
    apiClient<Record<string, unknown>>(`/pa/tasks/${id}/inputs`, {
      method: "POST",
      body,
    }),
  health: () => apiClient<PaHealth>("/pa/health"),
  listSources: () => apiClient<{ items: PaSource[]; total: number }>("/pa/sources"),
  createSource: (body: { kind?: "file" | "local"; title?: string; config: Record<string, unknown> }) =>
    apiClient<PaSource>("/pa/sources", { method: "POST", body }),
  pollSource: (id: string) =>
    apiClient<{
      source: PaSource;
      created: PaTrigger[];
      processed: unknown[];
      error: string | null;
    }>(`/pa/sources/${id}/poll`, { method: "POST" }),
  listTriggers: (
    params: { status?: string; source_id?: string; limit?: number; offset?: number } = {},
  ) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") search.set(key, String(value));
    }
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<PaTriggerList>(`/pa/triggers${suffix}`);
  },
  triggerAction: (
    id: string,
    action: "dispatch" | "dismiss" | "ignore" | "observe" | "stop",
  ) =>
    apiClient<{ trigger: PaTrigger; task?: PaTask }>(
      `/pa/triggers/${encodeURIComponent(id)}/${action}`,
      { method: "POST" },
    ),
  getPolicy: () =>
    apiClient<{ active: PaPolicy; versions: PaPolicy[] }>("/pa/policy"),
  updatePolicy: (body: {
    allowed?: Record<string, unknown>;
    rules?: Record<string, unknown>[];
    accept_mode: "observe" | "auto";
    note?: string;
    base_revision?: number;
    confirm: boolean;
  }) => apiClient<{ active: PaPolicy; notified_tasks: number }>("/pa/policy", {
    method: "POST",
    body,
  }),
  listEffects: (params: { status?: string; limit?: number } = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") search.set(key, String(value));
    }
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<{ items: PaEffect[]; total: number }>(`/pa/effects${suffix}`);
  },
  timeline: (id: string, params: { before_seq?: number; after_seq?: number; limit?: number } = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined) search.set(key, String(value));
    }
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<PaTaskTimeline>(`/pa/tasks/${id}/timeline${suffix}`);
  },
  proposeTask: (body: {
    message: string;
    project_id?: string;
    title?: string;
    task_profile?: "standard" | "deep_research";
  }) =>
    apiClient<PaProposeResult>("/pa/amy/propose", { method: "POST", body }),
  writeMemory: (body: { text: string; why?: string; confirm: boolean }) =>
    apiClient<{ ok: boolean; event: PersonalLedgerRow }>("/pa/amy/memory", {
      method: "POST",
      body,
    }),
  listAttention: (params: { status?: string; task_id?: string; limit?: number } = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") search.set(key, String(value));
    }
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<PaAttentionList>(`/pa/attention${suffix}`);
  },
  respondAttention: (id: string, body: PaAttentionRespond) =>
    apiClient<PaAttention>(`/pa/attention/${id}/respond`, {
      method: "POST",
      body,
    }),
  listNotifications: (params: { status?: string; limit?: number } = {}) =>
    apiClient<PaNotificationList>(
      `/pa/notifications${params.status ? `?status=${encodeURIComponent(params.status)}` : ""}`,
    ),
  withdrawNotification: (id: string) =>
    apiClient<PaNotification>(`/pa/notifications/${id}/withdraw`, { method: "POST" }),
};
