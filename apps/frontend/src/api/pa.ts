import { apiClient } from "./client";
import type { BuildContextRef } from "./build";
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
  task_id: string | null;
  workspace_id?: string | null;
  session_id?: string | null;
  source_type?: "task" | "session" | string;
  project_name?: string;
  session_title?: string;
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

export interface PaAttentionMetrics {
  pending_total: number;
  pending_by_kind: Record<string, number>;
  resolved_window: number;
  approval_resolved_window: number;
  approval_outcomes_window: {
    "allowed-once": number;
    rejected: number;
    cancelled: number;
  };
  median_approval_response_seconds_window: number | null;
}

export interface PaAttentionSummary {
  window_days: number;
  metrics: PaAttentionMetrics;
  receipts: PaAttention[];
}

export interface PaProjectStateEntry {
  log_id: number;
  text: string;
  source: Record<string, unknown>;
  actor: string;
  created_at: string;
}

export interface PaProjectState {
  schema_version?: number;
  focus: string;
  brief: string;
  decisions: PaProjectStateEntry[];
  constraints: PaProjectStateEntry[];
  open_loops: PaProjectStateEntry[];
  next_steps: PaProjectStateEntry[];
  notes?: PaProjectStateEntry[];
  recent_changes: {
    log_id: number;
    session_id: string;
    run_id?: string | null;
    summary: string;
    changed_files?: string[];
    artifacts_count?: number;
    open_interactions?: number;
    at?: string;
  }[];
  links?: {
    primary_session_id?: string | null;
    sessions?: { session_id: string; last_checkpoint_log_id?: number; last_seq?: number | null; summary?: string; at?: string }[];
    work_items?: Record<string, unknown>[];
  };
  last_review?: { log_id: number; summary: string; created_at?: string } | null;
}

export type PaUnderstandingKind =
  | "architecture"
  | "invariant"
  | "command"
  | "domain_rule"
  | "gotcha"
  | "failed_attempt"
  | "root_cause"
  | "pattern";

export type PaUnderstandingScopeType = "repo" | "path" | "symbol" | "topic";

export interface PaUnderstandingScope {
  type: PaUnderstandingScopeType;
  value: string;
}

export interface PaUnderstandingEvidence {
  type: string;
  path?: string;
  sha256?: string;
  log_id?: number;
  ref?: string;
  result?: string;
  note?: string;
}

export interface PaUnderstandingClaim {
  id: string;
  workspace_id: string;
  kind: PaUnderstandingKind;
  text: string;
  scope: PaUnderstandingScope;
  evidence: PaUnderstandingEvidence[];
  depends_on: { path: string; sha256: string }[];
  status: "candidate" | "active" | "superseded" | "retracted" | string;
  verification: "inferred" | "evidenced" | "verified" | string;
  origin: string;
  model_meta?: Record<string, unknown> | null;
  superseded_by?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  confirmed_at?: string | null;
  last_verified_at?: string | null;
  valid_from?: string | null;
  invalid_at?: string | null;
  stale_at?: string | null;
  stale_reason?: string | null;
  stale: boolean;
  freshness?: string;
}

export interface PaUnderstandingCreateBody {
  kind: PaUnderstandingKind;
  text: string;
  scope: PaUnderstandingScope;
  evidence: PaUnderstandingEvidence[];
  verification?: "evidenced" | "verified";
}

export interface PaProjectLog {
  id: number;
  workspace_id: string;
  session_id: string | null;
  run_id?: string | null;
  task_id?: string | null;
  kind: string;
  status: string;
  summary: string;
  payload: Record<string, unknown>;
  source: Record<string, unknown>;
  actor: string;
  target_log_id?: number | null;
  created_at: string | null;
}

export interface PaProjectCheckpointBrief {
  log_id: number;
  session_id: string | null;
  summary: string;
  to_seq?: number | null;
  changed_files: string[];
  created_at: string | null;
}

export interface PaProjectSummary {
  id: string;
  name: string;
  slug: string;
  root_path: string;
  archived?: boolean;
  state: {
    revision: number;
    focus: string;
    open_loops: number;
    decisions: number;
    constraints: number;
    pending_candidates: number;
    updated_at: string | null;
  };
  latest_checkpoint: PaProjectCheckpointBrief | null;
  pending_attention_count: number;
}

export interface PaProjectSync {
  pending_jobs: number;
  running_jobs: number;
  latest_checkpoint_id: number | null;
  last_checkpoint_at: string | null;
  last_synced_at: string | null;
}

export interface PaPrimarySession {
  id: string;
  title: string;
  kind?: string;
  status: string;
  updated_at: string | null;
}

export interface PaBriefPreview {
  workspace_id: string;
  enabled: boolean;
  revision: number;
  text: string;
  chars: number;
  limit: number;
}

export interface PaProjectDetail {
  can_write?: boolean;
  project: {
    id: string;
    name: string;
    slug: string;
    root_path: string;
    archived_at?: string | null;
    primary_session_id?: string | null;
  };
  state: { workspace_id: string; revision: number; updated_at: string | null; state: PaProjectState };
  candidates: PaProjectLog[];
  sessions: {
    id: string;
    title: string;
    kind: string;
    status: string;
    archived?: boolean;
    updated_at: string | null;
    task_id?: string | null;
    latest_checkpoint: PaProjectCheckpointBrief | null;
  }[];
  checkpoints: PaProjectLog[];
  tasks: PaTask[];
  sync?: PaProjectSync;
  reviews?: PaProjectLog[];
  primary_session?: PaPrimarySession | null;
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
  dispatch_mode?: PaDispatchMode;
  session_id?: string | null;
  template_id?: string | null;
  template?: Record<string, unknown> | null;
}

export interface PaTaskTemplate {
  id: string;
  name: string;
  instructions: string;
  acceptance: string[];
  default_dispatch_mode: PaDispatchMode;
  deliverable_preset?: string | null;
  builtin: boolean;
}

export type PaDispatchMode = "auto" | "existing_session" | "new_session" | "new_worktree";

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
  workspace_id?: string | null;
  session_id?: string | null;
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
  listTaskTemplates: () =>
    apiClient<{ items: PaTaskTemplate[]; total: number }>("/pa/task-templates"),
  createTaskTemplate: (body: {
    name: string;
    instructions?: string;
    acceptance?: string[];
    default_dispatch_mode?: PaDispatchMode;
    deliverable_preset?: string | null;
  }) =>
    apiClient<PaTaskTemplate>("/pa/task-templates", { method: "POST", body }),
  updateTaskTemplate: (
    id: string,
    body: {
      name?: string;
      instructions?: string;
      acceptance?: string[];
      default_dispatch_mode?: PaDispatchMode;
      deliverable_preset?: string | null;
    },
  ) =>
    apiClient<PaTaskTemplate>(`/pa/task-templates/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteTaskTemplate: (id: string) =>
    apiClient<{ ok: boolean; id: string }>(
      `/pa/task-templates/${encodeURIComponent(id)}`,
      { method: "DELETE" },
    ),
  listTasks: (params: { stage?: string; project_id?: string; workspace_id?: string; session_id?: string; q?: string; limit?: number; offset?: number } = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") search.set(key, String(value));
    }
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<PaTaskList>(`/pa/tasks${suffix}`);
  },
  getTask: (id: string) => apiClient<PaTask>(`/pa/tasks/${id}`),
  createTask: (spec: Partial<PaTaskSpec> & { goal: string }) =>
    apiClient<PaTask>("/pa/tasks", { method: "POST", body: spec }),
  controlTask: (
    id: string,
    body: {
      action: "start" | "continue" | "retry" | "stop" | "steer" | "done";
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
  writeMemory: (body: { text: string; why?: string; confirm: boolean }) =>
    apiClient<{ ok: boolean; event: PersonalLedgerRow }>("/pa/amy/memory", {
      method: "POST",
      body,
    }),
  listProjects: () => apiClient<{ items: PaProjectSummary[]; total: number }>("/pa/projects"),
  getProject: (workspaceId: string) =>
    apiClient<PaProjectDetail>(`/pa/projects/${encodeURIComponent(workspaceId)}`),
  projectCheckpoints: (
    workspaceId: string,
    sessionId: string,
    params: { limit?: number; offset?: number } = {},
  ) => {
    const search = new URLSearchParams();
    if (params.limit != null) search.set("limit", String(params.limit));
    if (params.offset != null) search.set("offset", String(params.offset));
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<{ items: PaProjectLog[]; has_more: boolean; limit: number; offset: number }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/sessions/${encodeURIComponent(sessionId)}/checkpoints${suffix}`,
    );
  },
  projectState: (workspaceId: string) =>
    apiClient<{ workspace_id: string; revision: number; updated_at: string | null; state: PaProjectState; candidates: PaProjectLog[] }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/state`,
    ),
  addProjectEntry: (
    workspaceId: string,
    body: { kind: "note" | "decision" | "constraint" | "open_loop" | "next_step"; text: string; status?: "applied" | "candidate" },
  ) =>
    apiClient<{ entry: PaProjectLog; state: { workspace_id: string; revision: number; state: PaProjectState } }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/entries`,
      { method: "POST", body },
    ),
  confirmProjectLog: (workspaceId: string, logId: number, text?: string) =>
    apiClient<{ entry: PaProjectLog; state: { workspace_id: string; revision: number; state: PaProjectState } }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/log/${logId}/confirm`,
      { method: "POST", body: text ? { text } : {} },
    ),
  rejectProjectLog: (workspaceId: string, logId: number) =>
    apiClient<{ entry: PaProjectLog; state: { workspace_id: string; revision: number; state: PaProjectState } }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/log/${logId}/reject`,
      { method: "POST" },
    ),
  rebuildProject: (workspaceId: string) =>
    apiClient<{ workspace_id: string; revision: number; state: PaProjectState }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/rebuild`,
      { method: "POST" },
    ),
  projectUnderstandings: (
    workspaceId: string,
    params: {
      scope_type?: string;
      scope_value?: string;
      kind?: string;
      q?: string;
      include_stale?: boolean;
      include_candidates?: boolean;
      limit?: number;
    } = {},
  ) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") search.set(key, String(value));
    }
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<{ workspace_id: string; items: PaUnderstandingClaim[]; total: number }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/understandings${suffix}`,
    );
  },
  addProjectUnderstanding: (
    workspaceId: string,
    body: PaUnderstandingCreateBody,
  ) =>
    apiClient<PaUnderstandingClaim>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/understandings`,
      { method: "POST", body },
    ),
  confirmProjectUnderstanding: (workspaceId: string, claimId: string) =>
    apiClient<PaUnderstandingClaim>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/understandings/${encodeURIComponent(claimId)}/confirm`,
      { method: "POST" },
    ),
  rejectProjectUnderstanding: (workspaceId: string, claimId: string, reason = "") =>
    apiClient<PaUnderstandingClaim>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/understandings/${encodeURIComponent(claimId)}/reject`,
      { method: "POST", body: { reason } },
    ),
  retractProjectUnderstanding: (workspaceId: string, claimId: string, reason = "") =>
    apiClient<PaUnderstandingClaim>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/understandings/${encodeURIComponent(claimId)}/retract`,
      { method: "POST", body: { reason } },
    ),
  verifyProjectUnderstanding: (workspaceId: string, claimId: string) =>
    apiClient<PaUnderstandingClaim>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/understandings/${encodeURIComponent(claimId)}/verify`,
      { method: "POST" },
    ),
  supersedeProjectUnderstanding: (
    workspaceId: string,
    claimId: string,
    body: {
      text?: string;
      kind?: PaUnderstandingKind;
      scope?: PaUnderstandingScope;
      evidence?: PaUnderstandingEvidence[];
      verification?: "evidenced" | "verified";
    },
  ) =>
    apiClient<PaUnderstandingClaim>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/understandings/${encodeURIComponent(claimId)}/supersede`,
      { method: "POST", body },
    ),
  distillProjectUnderstanding: (workspaceId: string) =>
    apiClient<{ job_id: string; kind: string; status: string }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/understandings/distill`,
      { method: "POST" },
    ),
  syncProject: (workspaceId: string) =>
    apiClient<{ queued: string[]; sessions: number }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/sync`,
      { method: "POST" },
    ),
  setPrimarySession: (workspaceId: string, sessionId: string) =>
    apiClient<{ workspace_id: string; primary_session_id: string }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/primary-session`,
      { method: "PUT", body: { session_id: sessionId } },
    ),
  briefPreview: (workspaceId: string) =>
    apiClient<PaBriefPreview>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/brief-preview`,
    ),
  setBriefSettings: (workspaceId: string, enabled: boolean) =>
    apiClient<{ workspace_id: string; enabled: boolean; revision: number }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/brief-settings`,
      { method: "PUT", body: { enabled } },
    ),
  sendProjectMessage: (
    workspaceId: string,
    body: { text: string; session_id?: string; mode?: "queue" | "steer" },
  ) =>
    apiClient<{ session_id: string; run_id: string | null; queued: boolean }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/messages`,
      { method: "POST", body },
    ),
  promoteProjectLog: (workspaceId: string, logId: number, confirm = true, memoryType?: string) =>
    apiClient<{ ok: boolean; item: Record<string, unknown>; source: Record<string, unknown> }>(
      `/pa/projects/${encodeURIComponent(workspaceId)}/log/${logId}/memory`,
      { method: "POST", body: { confirm, ...(memoryType ? { memory_type: memoryType } : {}) } },
    ),
  reviewProject: (workspaceId: string, period?: string) =>
    apiClient<{
      review: PaProjectLog;
      state: { workspace_id: string; revision: number; updated_at: string | null; state: PaProjectState };
      created: boolean;
    }>(`/pa/projects/${encodeURIComponent(workspaceId)}/review`, {
      method: "POST",
      body: period ? { period } : {},
    }),
  listAttention: (params: { status?: string; task_id?: string; limit?: number } = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") search.set(key, String(value));
    }
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<PaAttentionList>(`/pa/attention${suffix}`);
  },
  attentionSummary: (params: { days?: number; receipts_limit?: number } = {}) => {
    const search = new URLSearchParams();
    if (params.days) search.set("days", String(params.days));
    if (params.receipts_limit) search.set("receipts_limit", String(params.receipts_limit));
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<PaAttentionSummary>(`/pa/attention/summary${suffix}`);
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
