import { apiClient, apiClientBlob } from "./client";
import type { AttachmentPayload } from "./chat";

export type BuildPermissionMode = "read-only" | "workspace-write" | "danger-full-access";

export interface BuildCapabilities {
  permission: BuildPermissionMode;
  /** @deprecated 旧版自定义能力字段，仅用于兼容历史项目响应。 */
  network?: { mode: "off" | "allowlist" | "full"; hosts: string[] };
  extra_read_roots?: string[];
  git?: { enabled: boolean; provider: string; scopes: string[] };
  write?: boolean;
  host_access?: boolean;
}

export interface BuildWorkspace {
  id: string;
  name: string;
  path: string;
  root_path: string;
  slug: string;
  status: string;
  tenant_id?: number | null;
  kind?: "project" | "worktree" | string;
  archived?: boolean;
  archived_at?: string | null;
  capabilities: BuildCapabilities;
  managed?: boolean;
  restarted_sessions?: number;
  access?: "read" | "write" | "manage" | "owner" | string;
  shared?: boolean;
  can_write?: boolean;
  can_manage?: boolean;
  can_delete?: boolean;
  created_at: string;
  updated_at: string;
}

export interface BuildProjectRoots {
  roots: string[];
  server_roots?: string[];
  assets: string[];
}

export interface BuildSession {
  id: string;
  workspace_id: string;
  title: string;
  kind: "build" | "creator" | string;
  preset: string;
  status: "idle" | "running" | "waiting" | "failed" | "cancelled" | "interrupted" | string;
  model: string;
  pinned?: boolean;
  archived?: boolean;
  reasoning_effort?: string;
  variant?: string;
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

/** 模型变体：附着在模型上的命名请求预设（如推理强度档位）。 */
export interface BuildVariant {
  id: string;
  reasoning_effort?: string;
  body?: Record<string, unknown>;
}

export interface BuildModelOption {
  id: string;
  model?: string;
  name?: string;
  provider_id: number | null;
  provider_name: string;
  provider_kind: string;
  is_primary: boolean;
  degraded: boolean;
  degraded_reason: string;
  metadata: BuildModelMetadata;
  variants?: BuildVariant[];
  default_variant?: string;
}

export interface BuildModelsResponse {
  bound: boolean;
  degraded: boolean;
  degraded_reason: string;
  default_model?: string;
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
  kb_document_id?: string | null;
  deleted_at?: string | null;
  created_at: string;
}

export interface BuildArtifactVersion {
  id: string;
  artifact_id: string;
  path: string;
  size: number;
  sha256: string;
  reason: string;
  note: string;
  created_by: number | null;
  created_at: string | null;
}

export interface BuildContextRef {
  type:
    | "kb_database"
    | "kb_collection"
    | "kb_document"
    | "build_session"
    | "build_artifact"
    | "personal_quote"
    | "memory_item"
    | "local_file"
    | "local_dir"
    | string;
  label?: string;
  name?: string;
  database_name?: string;
  collection_name?: string;
  document_id?: string;
  event_id?: string;
  memory_id?: string;
  artifact_id?: string;
  session_id?: string;
  root_id?: string;
  workspace_id?: string;
  path?: string;
  title?: string;
  text?: string;
  mime_type?: string;
  size?: number;
  description?: string;
  source_hash?: string;
  truncated?: boolean;
}

export interface BuildRefCandidates {
  workspace_files?: {
    type: "workspace_file";
    workspace_id: string;
    path: string;
    title: string;
    label: string;
  }[];
  databases: { type: "kb_database"; name: string; description: string; label: string }[];
  collections: {
    type: "kb_collection";
    database_name: string;
    collection_name: string;
    description: string;
    label: string;
  }[];
  documents: {
    type: "kb_document";
    document_id: string;
    title: string;
    database_name: string;
    collection_name: string;
    label: string;
  }[];
  artifacts: {
    type: "build_artifact";
    artifact_id: string;
    path: string;
    title: string;
    session_id: string;
    label: string;
  }[];
}

export interface LocalReferenceRoot {
  id: string;
  name: string;
  path: string;
  created_at: string | null;
  ref: BuildContextRef;
}

export interface LocalEntry {
  name: string;
  path: string;
  kind: "dir" | "file";
  size: number | null;
  mtime: string | null;
  supported: boolean;
  ref: BuildContextRef;
}

export interface LocalEntries {
  root_id: string;
  path: string;
  entries: LocalEntry[];
  truncated: boolean;
  current_ref: BuildContextRef;
}

export interface LocalRootsResponse {
  roots: LocalReferenceRoot[];
}

export interface BuildFolderPickResult {
  status: "selected" | "cancelled";
  path?: string;
  name?: string;
}

export interface BuildFolderBrowseEntry {
  name: string;
  path: string;
}

export interface BuildFolderBrowse {
  path: string;
  parent: string | null;
  entries: BuildFolderBrowseEntry[];
  roots: string[];
  truncated: boolean;
}

export interface BuildTreeNode {
  path: string;
  name: string;
  kind: "dir" | "file";
  size?: number;
  children?: BuildTreeNode[];
}

export interface BuildFileTree {
  root: string;
  path: string;
  children: BuildTreeNode[];
  truncated: boolean;
}

export interface BuildFileContent {
  path: string;
  size: number;
  binary: boolean;
  truncated: boolean;
  content: string | null;
}

export interface BuildGitFile {
  status: string;
  path: string;
}

export interface BuildGitLogEntry {
  hash: string;
  author: string;
  date: string;
  subject: string;
}

export interface BuildGitStatus {
  is_repo: boolean;
  branch: string;
  files: BuildGitFile[];
  dirty: boolean;
  log: BuildGitLogEntry[];
}

export interface BuildGitDiff {
  path: string;
  diff: string;
  untracked: boolean;
  binary: boolean;
}

export interface BuildCommitResult {
  ok: boolean;
  commit: string;
  message: string;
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
  has_more: boolean;
  interactions: BuildInteraction[];
  artifacts: BuildArtifact[];
  trash: BuildArtifact[];
  runs: BuildRun[];
}

export interface BuildEventsResponse {
  session: BuildSession;
  events: BuildEvent[];
  has_more: boolean;
  pending: BuildInteraction[];
}

export interface BuildSessionList {
  items: BuildSession[];
  total: number;
  has_more: boolean;
  limit: number;
  offset: number;
}

export interface BuildSendResponse {
  run_id: string | null;
  session_id: string;
  queued?: boolean;
  input_id?: string;
  mode?: string;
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
  interaction_timeout_seconds?: number;
  local_notify?: boolean;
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
  pickFolder: () =>
    apiClient<BuildFolderPickResult>("/build/folders/pick", { method: "POST" }),
  browseFolders: (path = "", scope: "user" | "server" = "user") => {
    const search = new URLSearchParams();
    if (path) search.set("path", path);
    if (scope !== "user") search.set("scope", scope);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<BuildFolderBrowse>(`/build/folders/browse${suffix}`);
  },
  workspaces: () => apiClient<BuildWorkspace[]>("/build/workspaces"),
  allWorkspaces: () =>
    apiClient<BuildWorkspace[]>("/build/workspaces?include_archived=true"),
  createWorkspace: (body: { name?: string; path?: string; slug?: string }) =>
    apiClient<BuildWorkspace>("/build/workspaces", { method: "POST", body }),
  patchWorkspace: (
    id: string,
    body: {
      name?: string;
      capabilities?: Partial<BuildCapabilities>;
      archived?: boolean;
      confirm?: boolean;
    },
  ) =>
    apiClient<BuildWorkspace>(`/build/workspaces/${id}`, {
      method: "PATCH",
      body,
    }),
  deleteWorkspace: (id: string, deleteFiles = false) =>
    apiClient<{ ok: boolean; id: string; deleted_files: boolean }>(
      `/build/workspaces/${id}?confirm=true&delete_files=${deleteFiles ? "true" : "false"}`,
      { method: "DELETE" },
    ),
  patchSessionCapabilities: (
    sessionId: string,
    body: { capabilities: Partial<BuildCapabilities>; confirm?: boolean },
  ) =>
    apiClient<BuildSession>(`/build/sessions/${sessionId}/capabilities`, {
      method: "PATCH",
      body,
    }),
  sessions: (params?: {
    limit?: number;
    offset?: number;
    q?: string;
    archived?: boolean;
    pinned?: boolean;
    workspace_id?: string;
  }) => {
    const search = new URLSearchParams();
    if (params?.limit != null) search.set("limit", String(params.limit));
    if (params?.offset != null) search.set("offset", String(params.offset));
    if (params?.q) search.set("q", params.q);
    if (params?.archived != null) search.set("archived", String(params.archived));
    if (params?.pinned != null) search.set("pinned", String(params.pinned));
    if (params?.workspace_id) search.set("workspace_id", params.workspace_id);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<BuildSessionList>(`/build/sessions${suffix}`);
  },
  models: () => apiClient<BuildModelsResponse>("/build/models"),
  sessionsInWorkspace: (workspaceId: string) =>
    apiClient<BuildSessionList>(
      `/build/sessions?workspace_id=${encodeURIComponent(workspaceId)}`,
    ),
  session: (
    id: string,
    params?: { before_seq?: number; after_seq?: number; limit?: number },
  ) => {
    const search = new URLSearchParams();
    if (params?.before_seq != null) search.set("before_seq", String(params.before_seq));
    if (params?.after_seq != null) search.set("after_seq", String(params.after_seq));
    if (params?.limit != null) search.set("limit", String(params.limit));
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<BuildDetail>(`/build/sessions/${id}${suffix}`);
  },
  events: (
    id: string,
    params?: { before_seq?: number; after_seq?: number; limit?: number },
  ) => {
    const search = new URLSearchParams();
    if (params?.before_seq != null) search.set("before_seq", String(params.before_seq));
    if (params?.after_seq != null) search.set("after_seq", String(params.after_seq));
    if (params?.limit != null) search.set("limit", String(params.limit));
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<BuildEventsResponse>(`/build/sessions/${id}/events${suffix}`);
  },
  live: (id: string) =>
    apiClient<{ text: string; reasoning: string; updated_at: string | null }>(
      `/build/sessions/${id}/live`,
    ),
  deleteSession: (id: string) =>
    apiClient<{ ok: boolean }>(`/build/sessions/${id}`, { method: "DELETE" }),
  patchSession: (
    id: string,
    body: { title?: string; pinned?: boolean; archived?: boolean },
  ) =>
    apiClient<BuildSession>(`/build/sessions/${id}`, {
      method: "PATCH",
      body,
    }),
  createSession: (kind: "build" | "creator", title = "", workspaceId?: string) =>
    apiClient<BuildSession>("/build/sessions", {
      method: "POST",
      body: { kind, title, ...(workspaceId ? { workspace_id: workspaceId } : {}) },
    }),
  patchSessionModel: (
    sessionId: string,
    body: { model?: string; reasoning_effort?: string; variant?: string },
  ) =>
    apiClient<BuildSession>(`/build/sessions/${sessionId}/model`, {
      method: "PATCH",
      body,
    }),
  send: (
    id: string,
    text: string,
    attachments: AttachmentPayload[] = [],
    mode: "queue" | "steer" = "queue",
    contextRefs: BuildContextRef[] = [],
  ) =>
    apiClient<BuildSendResponse>(`/build/sessions/${id}/messages`, {
      method: "POST",
      body: {
        text,
        attachments,
        mode,
        ...(contextRefs.length ? { context_refs: contextRefs } : {}),
      },
    }),
  command: (id: string, command: string) =>
    apiClient<BuildSendResponse>(`/build/sessions/${id}/command`, {
      method: "POST",
      body: { command },
    }),
  refCandidates: (workspaceId?: string, q = "") => {
    const search = new URLSearchParams();
    if (workspaceId) search.set("workspace_id", workspaceId);
    if (q) search.set("q", q);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<BuildRefCandidates>(`/build/refs/candidates${suffix}`);
  },
  localRoots: () => apiClient<LocalRootsResponse>("/build/local-roots"),
  addLocalRoot: (path: string) =>
    apiClient<LocalReferenceRoot>("/build/local-roots", {
      method: "POST",
      body: { path },
    }),
  removeLocalRoot: (rootId: string) =>
    apiClient<{ ok: boolean; id: string }>(`/build/local-roots/${rootId}`, {
      method: "DELETE",
    }),
  localEntries: (rootId: string, path = "", q = "") => {
    const search = new URLSearchParams();
    if (path) search.set("path", path);
    if (q) search.set("q", q);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<LocalEntries>(`/build/local-roots/${rootId}/entries${suffix}`);
  },
  importArtifact: (
    sessionId: string,
    artifactId: string,
    body: { database_name: string; collection_name: string; confirm: boolean },
  ) =>
    apiClient<{
      ok: boolean;
      artifact_id: string;
      document_id: string;
      chunk_count: number;
    }>(`/build/sessions/${sessionId}/artifacts/${artifactId}/import-kb`, {
      method: "POST",
      body,
    }),
  revealArtifact: (sessionId: string, artifactId: string) =>
    apiClient<{ ok: boolean; path: string }>(
      `/build/sessions/${sessionId}/artifacts/${artifactId}/reveal`,
      { method: "POST" },
    ),
  workspaceTree: (workspaceId: string, path = "") => {
    const search = new URLSearchParams();
    if (path) search.set("path", path);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<BuildFileTree>(`/build/workspaces/${workspaceId}/files/tree${suffix}`);
  },
  workspaceFile: (workspaceId: string, path: string) =>
    apiClient<BuildFileContent>(
      `/build/workspaces/${workspaceId}/files/content?path=${encodeURIComponent(path)}`,
    ),
  workspaceFileRaw: (workspaceId: string, path: string) =>
    apiClientBlob(
      `/build/workspaces/${workspaceId}/files/raw?path=${encodeURIComponent(path)}`,
    ),
  revealWorkspaceFile: (workspaceId: string, path = "") => {
    const search = new URLSearchParams();
    if (path) search.set("path", path);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiClient<{ ok: boolean; path: string }>(
      `/build/workspaces/${workspaceId}/files/reveal${suffix}`,
      { method: "POST" },
    );
  },
  workspaceGitStatus: (workspaceId: string) =>
    apiClient<BuildGitStatus>(`/build/workspaces/${workspaceId}/git/status`),
  workspaceGitDiff: (workspaceId: string, path?: string, base = "HEAD") => {
    const search = new URLSearchParams();
    if (path) search.set("path", path);
    if (base) search.set("base", base);
    return apiClient<BuildGitDiff>(
      `/build/workspaces/${workspaceId}/git/diff?${search.toString()}`,
    );
  },
  workspaceGitCommit: (workspaceId: string, message: string, confirm: boolean) =>
    apiClient<BuildCommitResult>(`/build/workspaces/${workspaceId}/git/commit`, {
      method: "POST",
      body: { message, confirm },
    }),
  cancel: (id: string) =>
    apiClient<{ ok: boolean; cancelled: boolean }>(
      `/build/sessions/${id}/cancel`,
      { method: "POST" },
    ),
  continueSession: (id: string) =>
    apiClient<BuildSendResponse>(`/build/sessions/${id}/continue`, {
      method: "POST",
    }),
  killJob: (sessionId: string, jobId: string, reason?: string) =>
    apiClient<{ ok: boolean; queued: boolean; job_id: string }>(
      `/build/sessions/${sessionId}/jobs/${encodeURIComponent(jobId)}/kill`,
      { method: "POST", body: { ...(reason ? { reason } : {}) } },
    ),
  respond: (sessionId: string, interactionId: string, response: Record<string, unknown>) =>
    apiClient<{ ok: boolean; response: Record<string, unknown> }>(
      `/build/sessions/${sessionId}/interactions/${interactionId}/respond`,
      { method: "POST", body: { response } },
    ),
  artifacts: (id: string) =>
    apiClient<BuildArtifact[]>(`/build/sessions/${id}/artifacts`),
  artifactVersions: (sessionId: string, artifactId: string) =>
    apiClient<{ artifact: BuildArtifact; versions: BuildArtifactVersion[] }>(
      `/build/sessions/${sessionId}/artifacts/${artifactId}/versions`,
    ),
  restoreArtifact: (sessionId: string, artifactId: string, versionId: string | null) =>
    apiClient<{
      ok: boolean;
      artifact: BuildArtifact;
      restored_version: BuildArtifactVersion;
      pre_restore_version_id: string | null;
    }>(`/build/sessions/${sessionId}/artifacts/${artifactId}/restore`, {
      method: "POST",
      body: { version_id: versionId, confirm: true },
    }),
  purgeArtifact: (sessionId: string, artifactId: string) =>
    apiClient<{ ok: boolean; artifact_id: string; deleted_versions: number }>(
      `/build/sessions/${sessionId}/artifacts/${artifactId}?confirm=true`,
      { method: "DELETE" },
    ),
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
