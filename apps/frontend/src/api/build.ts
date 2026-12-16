import { apiClient } from "./client";
import type { AttachmentPayload } from "./chat";

export interface BuildCapabilities {
  network: { mode: "off" | "allowlist"; hosts: string[] };
  extra_read_roots: string[];
  git: { enabled: boolean; provider: string; scopes: string[] };
  write: boolean;
}

export interface BuildWorkspace {
  id: string;
  name: string;
  path: string;
  root_path: string;
  slug: string;
  status: string;
  capabilities: BuildCapabilities;
  managed?: boolean;
  restarted_sessions?: number;
  created_at: string;
  updated_at: string;
}

export interface BuildProjectRoots {
  roots: string[];
  assets: string[];
}

export interface BuildGitCredential {
  id: number;
  provider: string;
  host: string;
  credential_hint: string;
  has_token: boolean;
  credential_key_version: number;
  updated_at: string | null;
}

export interface BuildSession {
  id: string;
  workspace_id: string;
  title: string;
  kind: "build" | "creator" | string;
  preset: string;
  status: "idle" | "running" | "waiting" | "failed" | "cancelled" | string;
  model: string;
  reasoning_effort?: string;
  restarted?: boolean;
  capabilities_override?: Partial<BuildCapabilities>;
  last_message: string;
  last_prompt: string;
  created_at: string;
  updated_at: string;
}

export interface BuildModelMetadata {
  context_window: number;
  max_tokens: number;
  vision: boolean;
  reasoning: boolean;
  native_tools: boolean;
}

export interface BuildModelOption {
  id: string;
  provider_id: number | null;
  provider_name: string;
  provider_kind: string;
  is_primary: boolean;
  degraded: boolean;
  degraded_reason: string;
  metadata: BuildModelMetadata;
}

export interface BuildModelsResponse {
  bound: boolean;
  degraded: boolean;
  degraded_reason: string;
  models: BuildModelOption[];
  efforts: string[];
  metadata: BuildModelMetadata;
}

export interface BuildEvent {
  seq: number;
  type: string;
  data: Record<string, unknown>;
  run_id: string | null;
  created_at: string;
}

export interface BuildInteraction {
  id: string;
  kind: "approval" | "question" | string;
  request_id: string;
  payload: Record<string, unknown>;
  status: string;
  response: Record<string, unknown> | null;
  created_at: string;
  answered_at: string | null;
}

export interface BuildArtifact {
  id: string;
  path: string;
  title: string;
  kind: string;
  size: number;
  sha256: string;
  created_at: string;
}

export interface BuildRun {
  id: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  error: string | null;
  usage: Record<string, unknown>;
}

export interface BuildDetail {
  session: BuildSession;
  events: BuildEvent[];
  interactions: BuildInteraction[];
  artifacts: BuildArtifact[];
  runs: BuildRun[];
}

export interface BuildStatus {
  ready: boolean;
  version: string;
  installed_version: string | null;
  profiles?: Record<string, unknown>;
  profile_error?: string | null;
  llm_bound?: boolean;
  llm_model?: string;
  build_bound?: boolean;
  build_model?: string;
  build_degraded?: boolean;
  build_degraded_reason?: string;
  active_runtimes?: string[];
  [key: string]: unknown;
}

export interface PluginOverview {
  ready: boolean;
  error?: string;
  profiles?: Record<string, unknown>;
  bundles?: Record<string, unknown>[];
  plugins?: Record<string, unknown>[];
  exemptions?: Record<string, unknown>;
  market_indexes?: string[];
  snapshots?: ProfileSnapshot[];
}

export interface ProfileSnapshot {
  id: string;
  profile: string;
  label: string;
  path?: string;
  files?: Record<string, unknown>;
  created_at: string | null;
}

export interface MarketIndex {
  url: string;
  title?: unknown;
  description?: unknown;
  error?: string;
}

export const buildAPI = {
  status: () => apiClient<BuildStatus>("/build/status"),
  bootstrap: () => apiClient<BuildStatus>("/build/bootstrap", { method: "POST" }),
  projectRoots: () => apiClient<BuildProjectRoots>("/build/project-roots"),
  workspaces: () => apiClient<BuildWorkspace[]>("/build/workspaces"),
  createWorkspace: (body: { name?: string; path?: string; slug?: string }) =>
    apiClient<BuildWorkspace>("/build/workspaces", { method: "POST", body }),
  patchWorkspace: (
    id: string,
    body: { name?: string; capabilities?: Partial<BuildCapabilities>; confirm?: boolean },
  ) =>
    apiClient<BuildWorkspace>(`/build/workspaces/${id}`, {
      method: "PATCH",
      body,
    }),
  patchSessionCapabilities: (
    sessionId: string,
    body: { capabilities: Partial<BuildCapabilities>; confirm?: boolean },
  ) =>
    apiClient<BuildSession>(`/build/sessions/${sessionId}/capabilities`, {
      method: "PATCH",
      body,
    }),
  gitCredentials: () => apiClient<BuildGitCredential[]>("/build/git-credentials"),
  saveGitCredential: (body: { provider?: string; host: string; token: string }) =>
    apiClient<BuildGitCredential>("/build/git-credentials", {
      method: "PUT",
      body: { provider: "github", ...body },
    }),
  deleteGitCredential: (id: number) =>
    apiClient<{ id: number; deleted: boolean }>(`/build/git-credentials/${id}`, {
      method: "DELETE",
    }),
  sessions: () => apiClient<BuildSession[]>("/build/sessions"),
  models: () => apiClient<BuildModelsResponse>("/build/models"),
  sessionsInWorkspace: (workspaceId: string) =>
    apiClient<BuildSession[]>(
      `/build/sessions?workspace_id=${encodeURIComponent(workspaceId)}`,
    ),
  session: (id: string) => apiClient<BuildDetail>(`/build/sessions/${id}`),
  live: (id: string) =>
    apiClient<{ text: string; reasoning: string; updated_at: string | null }>(
      `/build/sessions/${id}/live`,
    ),
  deleteSession: (id: string) =>
    apiClient<{ ok: boolean }>(`/build/sessions/${id}`, { method: "DELETE" }),
  createSession: (kind: "build" | "creator", title = "", workspaceId?: string) =>
    apiClient<BuildSession>("/build/sessions", {
      method: "POST",
      body: { kind, title, ...(workspaceId ? { workspace_id: workspaceId } : {}) },
    }),
  patchSessionModel: (
    sessionId: string,
    body: { model?: string; reasoning_effort?: string },
  ) =>
    apiClient<BuildSession>(`/build/sessions/${sessionId}/model`, {
      method: "PATCH",
      body,
    }),
  send: (id: string, text: string, attachments: AttachmentPayload[] = []) =>
    apiClient<{ run_id: string; session_id: string }>(
      `/build/sessions/${id}/messages`,
      { method: "POST", body: { text, attachments } },
    ),
  cancel: (id: string) =>
    apiClient<{ ok: boolean; cancelled: boolean }>(
      `/build/sessions/${id}/cancel`,
      { method: "POST" },
    ),
  respond: (sessionId: string, interactionId: string, response: Record<string, unknown>) =>
    apiClient<{ ok: boolean; response: Record<string, unknown> }>(
      `/build/sessions/${sessionId}/interactions/${interactionId}/respond`,
      { method: "POST", body: { response } },
    ),
  artifacts: (id: string) =>
    apiClient<BuildArtifact[]>(`/build/sessions/${id}/artifacts`),
};

export const pluginAPI = {
  overview: () => apiClient<PluginOverview>("/build/plugins"),
  snapshots: (profile?: string) =>
    apiClient<ProfileSnapshot[]>(
      `/build/plugins/snapshots${profile ? `?profile=${encodeURIComponent(profile)}` : ""}`,
    ),
  snapshot: (profile: string, label = "manual") =>
    apiClient<ProfileSnapshot>("/build/plugins/snapshots", {
      method: "POST",
      body: { profile, label },
    }),
  rollback: (snapshotId: string, confirm: boolean) =>
    apiClient<Record<string, unknown>>("/build/plugins/rollback", {
      method: "POST",
      body: { snapshot_id: snapshotId, confirm },
    }),
  install: (body: Record<string, unknown>) =>
    apiClient<Record<string, unknown>>("/build/plugins/bundles/install", {
      method: "POST",
      body,
    }),
  setBundleEnabled: (
    profile: string,
    name: string,
    enabled: boolean,
    confirm: boolean,
  ) =>
    apiClient<Record<string, unknown>>("/build/plugins/bundles/enabled", {
      method: "POST",
      body: { profile, name, enabled, confirm },
    }),
  setRowEnabled: (profile: string, entryId: string, enabled: boolean, confirm: boolean) =>
    apiClient<Record<string, unknown>>("/build/plugins/rows/enabled", {
      method: "POST",
      body: { profile, entry_id: entryId, enabled, confirm },
    }),
  remove: (profile: string, name: string, confirm: boolean) =>
    apiClient<Record<string, unknown>>("/build/plugins/bundles/remove", {
      method: "POST",
      body: { profile, name, confirm },
    }),
  update: (
    profile: string,
    name: string,
    version: string,
    spec: string | undefined,
    confirm: boolean,
  ) =>
    apiClient<Record<string, unknown>>("/build/plugins/bundles/update", {
      method: "POST",
      body: { profile, name, version, spec, confirm },
    }),
  market: (url?: string, text = "", offset = 0, limit = 20) => {
    const params = new URLSearchParams();
    if (url) params.set("url", url);
    if (text) params.set("text", text);
    params.set("offset", String(offset));
    params.set("limit", String(limit));
    return apiClient<{
      indexes: MarketIndex[] | Record<string, unknown>;
      configured?: string[];
      result?: unknown;
    }>(`/build/plugins/market?${params.toString()}`);
  },
  setIndexes: (indexes: string[], confirm: boolean) =>
    apiClient<{ ok: boolean; indexes: string[] }>("/build/plugins/market/indexes", {
      method: "PUT",
      body: { indexes, confirm },
    }),
};
