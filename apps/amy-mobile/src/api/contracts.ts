// 与 Ametrine 后端 apps/backend/src/mobile/views.py 投影契约保持一致。
// 字段变化时必须同步 apps/frontend/src/api/mobile.ts 与后端测试。

export interface MobileDeviceInfo {
  id: string;
  name: string;
  created_at?: string | null;
  last_seen_at?: string | null;
  push_subscriptions?: number;
  push_tokens?: number;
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

export interface MobileArtifact {
  id: string;
  title: string;
  path: string;
  kind: string;
  size: number;
  created_at?: string | null;
  previewable: boolean;
}

export interface MobileArtifactContent {
  id: string;
  title: string;
  path: string;
  size: number;
  binary: boolean;
  truncated: boolean;
  content: string | null;
}

export interface MobileSessionBrief {
  id: string;
  title: string;
  status: string;
  updated_at?: string | null;
}

export interface MobileDispatchWorkspace {
  id: string;
  name: string;
  primary_session?: MobileSessionBrief | null;
  sessions?: MobileSessionBrief[];
}

export interface MobileDeliverablePreset {
  preset: string;
  version: number;
  min_artifacts: number;
  required_evidence: string[];
  scan_placeholders: boolean;
}

export interface MobileDispatchOptions {
  workspaces: MobileDispatchWorkspace[];
  default_workspace_id: string | null;
  presets: MobileDeliverablePreset[];
  default_preset: string;
}

export interface MobileMemoryItem {
  event_id: string;
  excerpt: string;
  kind?: string;
  phase?: string;
  reasons?: string[];
  date?: string;
}

export interface MobileMemoryRecall {
  items: MobileMemoryItem[];
  count: number;
}

export interface MobileCompanion {
  id: string;
  name: string;
  tagline?: string;
  color?: string;
  space: string;
  is_default?: boolean;
  archived?: boolean;
}

export interface MobileMemoryEvidence {
  source_kind?: string;
  source_id?: string;
  quote?: string;
  quote_hash?: string;
}

export interface MobileMemoryCard {
  id: string;
  space: string;
  memory_type: string;
  status: string;
  review_status?: string;
  origin?: string;
  title?: string;
  text: string;
  summary?: string;
  evidence?: MobileMemoryEvidence[];
  pinned?: boolean;
  certified?: boolean;
  auto_accept_at?: string | null;
  observed_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  valid_from?: string | null;
  valid_until?: string | null;
  conflict_note?: string | null;
}

export interface MobileMemorySyncResult {
  cursor: string;
  full: boolean;
  resync_required: boolean;
  has_more: boolean;
  truncated: boolean;
  items: MobileMemoryCard[];
  deleted: string[];
  events: { seq: number; op: string; memory_id: string | null }[];
  head_seq: number;
  server_time?: string | null;
}

export interface MobileMemoryDigest {
  items: MobileMemoryCard[];
  version: string;
  chars: number;
}

export interface MobileMemoryList {
  items: MobileMemoryCard[];
  total: number;
}

export interface MobileMemoryConflict {
  id: string;
  items: MobileMemoryCard[];
}

export interface MobileMemoryRememberBody {
  text: string;
  memory_type?: string;
  space?: string;
  companion?: string;
}

export interface MobileDispatchBody {
  goal: string;
  request_id: string;
  title?: string;
  project_id?: string;
  acceptance?: string[];
  deliverable_preset?: string;
  approval_policy?: "standard" | "strict";
  memory_event_ids?: string[];
  dispatch_mode?: "auto" | "existing_session" | "new_session";
  session_id?: string;
}

export interface MobileProjectEntry {
  log_id?: number | null;
  text: string;
  created_at?: string | null;
}

export interface MobileProjectCheckpointBrief {
  log_id: number;
  summary: string;
  changed_files?: string[];
  created_at?: string | null;
}

export interface MobileProjectSummary {
  id: string;
  name: string;
  focus: string;
  confirmed: {
    decisions: number;
    constraints: number;
    open_loops: number;
    next_steps: number;
  };
  pending_candidates: number;
  open_loops: MobileProjectEntry[];
  next_steps: MobileProjectEntry[];
  primary_session: MobileSessionBrief | null;
  latest_checkpoint: MobileProjectCheckpointBrief | null;
  updated_at?: string | null;
}

export interface MobileProjectList {
  items: MobileProjectSummary[];
  total: number;
}

export interface MobileProjectSession extends MobileSessionBrief {
  kind?: string;
  latest_checkpoint: MobileProjectCheckpointBrief | null;
}

export interface MobileProjectCandidate {
  id: number;
  kind?: string | null;
  summary: string;
  actor?: string | null;
  created_at?: string | null;
}

export interface MobileProjectDetail {
  project: { id: string; name: string };
  primary_session?: MobileSessionBrief | null;
  state: {
    revision: number;
    updated_at?: string | null;
    focus: string;
    brief: string;
    decisions: MobileProjectEntry[];
    constraints: MobileProjectEntry[];
    open_loops: MobileProjectEntry[];
    next_steps: MobileProjectEntry[];
    notes: MobileProjectEntry[];
  };
  candidates: MobileProjectCandidate[];
  sessions: MobileProjectSession[];
  tasks: {
    id: string;
    title: string;
    stage: string;
    updated_at?: string | null;
    latest_report?: { state?: string | null; summary?: string | null } | null;
  }[];
  reviews: { id: number; summary: string; created_at?: string | null }[];
  sync: {
    pending_jobs: number;
    running_jobs: number;
    latest_checkpoint_id: number | null;
    last_checkpoint_at?: string | null;
    last_synced_at?: string | null;
  };
}

export interface MobileProjectCheckpoint {
  id: number;
  session_id?: string | null;
  summary: string;
  changed_files?: string[];
  created_at?: string | null;
}

export interface MobileProjectCheckpointPage {
  items: MobileProjectCheckpoint[];
  has_more: boolean;
  limit: number;
  offset: number;
}

export interface MobileProjectMessageBody {
  text: string;
  session_id?: string;
}

export interface MobileControlBody {
  action: "continue" | "retry" | "stop" | "steer" | "done";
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

export interface MobilePushConfig {
  push_enabled: boolean;
  vapid_public_key: string | null;
  reason: string;
  native_push?: {
    provider: string;
    enabled: boolean;
  };
}

export interface NativePushTokenBody {
  provider: "expo";
  token: string;
  platform: "ios" | "android";
  locale: string;
}

export interface NativePushTokenInfo {
  id: string;
  provider: string;
  platform: string;
  locale: string;
  created_at?: string | null;
  updated_at?: string | null;
}
