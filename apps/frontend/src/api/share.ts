// src/api/share.ts
// 跨租户共享合同、密钥轮换与能力令牌 API 客户端。
import { apiClient } from "./client";
import { API_BASE } from "./base";

export type ShareMode = "trusted_local_node" | "e2ee_space";
export type ShareResourceType = "database" | "artifact" | "project" | "agent_task" | "memory";
export type ShareContractStatus =
  | "pending"
  | "active"
  | "rejected"
  | "revoked"
  | "expired";

export interface ShareCapabilities {
  mode: ShareMode;
  server_key_escrow: boolean;
  server_can_decrypt: boolean;
  standard_kb_access: boolean;
  max_scopes: string[];
  key_delivery: string;
  key_wrap_scheme: string;
  revocation_effect: string;
  synced_plaintext_recallable: boolean;
  degraded: string[];
  degraded_reasons: Record<string, string>;
  notice: string;
  recall_notice: string;
}

export interface ShareContract {
  id: string;
  owner_tenant_id: number;
  grantee_tenant_id: number;
  resource_type: string;
  resource_id: string;
  mode: ShareMode;
  scopes: string[];
  status: ShareContractStatus;
  stored_status: string;
  key_version: number;
  key_wrap_scheme: string;
  expires_at: string | null;
  created_by: number | null;
  created_at: string | null;
  updated_at: string | null;
  accepted_by: number | null;
  accepted_at: string | null;
  rejected_by: number | null;
  rejected_at: string | null;
  revoked_by: number | null;
  revoked_at: string | null;
  revoke_reason: string;
  ciphertext: {
    uploaded: boolean;
    version: number;
    sha256: string | null;
    bytes: number;
    updated_at: string | null;
  };
  capabilities: ShareCapabilities;
  degraded: string[];
  degraded_reasons: Record<string, string>;
  notice: string;
  recall_notice: string;
  synced_plaintext_recallable: boolean;
  meta: Record<string, unknown>;
}

export interface ShareArtifactMeta {
  id: string;
  title: string;
  path: string;
  kind: string;
  size: number;
  sha256: string;
  workspace_id: string;
  created_at?: string | null;
}

export interface ShareArtifactAccess {
  contract_id: string;
  resource_type: "artifact";
  artifact: ShareArtifactMeta;
  mode: ShareMode;
  scopes: string[];
  key_version: number;
  capabilities: ShareCapabilities;
  degraded: string[];
  degraded_reasons: Record<string, string>;
  notice: string;
  recall_notice: string;
  content_endpoint: string;
}

export type ShareNoteKind = "comment" | "suggestion";
export type ShareNoteStatus = "open" | "accepted" | "declined";
export type ShareSide = "owner" | "grantee";

export interface ShareContractNote {
  id: string;
  contract_id: string;
  author_side: ShareSide;
  kind: ShareNoteKind;
  body: string;
  status: ShareNoteStatus;
  created_at?: string | null;
  resolved_at?: string | null;
}

export interface ShareNotesResult {
  contract_id: string;
  side: ShareSide;
  notes: ShareContractNote[];
}

export interface ShareCollaborationSnapshot {
  open_count: number;
  open_notes: Array<{
    id: string;
    author_side: ShareSide;
    kind: ShareNoteKind;
    body: string;
    status: ShareNoteStatus;
    created_at?: string | null;
  }>;
}

export interface ShareProjectStateEntry {
  text: string;
  actor: string;
  created_at: string;
  log_id?: number;
}

export interface ShareProjectRecentChange {
  summary: string;
  changed_files: string[];
  at: string;
  log_id?: number;
}

export interface ShareProjectStateSnapshot {
  focus: string;
  brief: string;
  decisions: ShareProjectStateEntry[];
  constraints: ShareProjectStateEntry[];
  open_loops: ShareProjectStateEntry[];
  next_steps: ShareProjectStateEntry[];
  notes: ShareProjectStateEntry[];
  recent_changes: ShareProjectRecentChange[];
}

export interface ShareProjectAccess {
  contract_id: string;
  resource_type: "project";
  project: {
    id: string;
    name: string;
    slug: string;
    revision: number;
    updated_at?: string | null;
  };
  brief: {
    text: string;
    revision: number;
    sections: Record<string, string[]>;
    truncated: boolean;
  };
  state: ShareProjectStateSnapshot;
  collaboration?: ShareCollaborationSnapshot;
  mode: ShareMode;
  scopes: string[];
  key_version: number;
  capabilities: ShareCapabilities;
  degraded: string[];
  degraded_reasons: Record<string, string>;
  notice: string;
  recall_notice: string;
}

export interface ShareAgentTaskReport {
  state: string;
  summary: string;
  next_action?: string | null;
  source: string;
  created_at?: string | null;
}

export interface ShareAgentTaskEvidence {
  kind: string;
  summary: string;
  hash: string | null;
  created_at?: string | null;
}

export interface ShareAgentTaskAttention {
  kind: string;
  human_action: string;
  status: string;
  created_at?: string | null;
}

export interface ShareMemoryItem {
  id: string;
  memory_type: string;
  text: string;
  summary?: string | null;
  space: string;
  pinned: boolean;
  certified: boolean;
  updated_at?: string | null;
}

export interface ShareMemoryAccess {
  contract_id: string;
  resource_type: "memory";
  memory: {
    scope: string;
    count: number;
    truncated: boolean;
    items: ShareMemoryItem[];
  };
  mode: ShareMode;
  scopes: string[];
  key_version: number;
  capabilities: ShareCapabilities;
  degraded: string[];
  degraded_reasons: Record<string, string>;
  notice: string;
  recall_notice: string;
}

export interface ShareAgentTaskAccess {
  contract_id: string;
  resource_type: "agent_task";
  task: {
    id: string;
    title: string;
    stage: string;
    created_at?: string | null;
    updated_at?: string | null;
    ended_at?: string | null;
  };
  latest_report: ShareAgentTaskReport | null;
  evidence: ShareAgentTaskEvidence[];
  attention: ShareAgentTaskAttention[];
  collaboration?: ShareCollaborationSnapshot;
  mode: ShareMode;
  scopes: string[];
  key_version: number;
  capabilities: ShareCapabilities;
  degraded: string[];
  degraded_reasons: Record<string, string>;
  notice: string;
  recall_notice: string;
}

export type ShareProposalKind =
  | "decision"
  | "constraint"
  | "open_loop"
  | "next_step"
  | "note";
export type ShareProposalStatus = "open" | "accepted" | "declined";

export interface ShareContractProposal {
  id: string;
  contract_id: string;
  kind: ShareProposalKind;
  text: string;
  status: ShareProposalStatus;
  applied_log_id?: number | null;
  created_at?: string | null;
  resolved_at?: string | null;
}

export interface ShareProposalsResult {
  contract_id: string;
  side?: ShareSide;
  proposals: ShareContractProposal[];
}

export interface ShareTaskInputResult {
  id: string;
  task_id: string;
  kind: string;
  text: string;
  status: string;
  source: "share_contract";
  created_at?: string | null;
  idempotent: boolean;
}

export interface ShareContractCreateBody {
  grantee_tenant_id: number;
  resource_type?: ShareResourceType;
  resource_id: string;
  mode: ShareMode;
  scopes: string[];
  wrapped_key?: string | null;
  expires_at?: string | null;
  meta?: Record<string, unknown>;
}

export interface ShareCapabilityResult {
  token: string;
  jti: string;
  expires_at: string;
  contract_id: string;
  mode: ShareMode;
  key_version: number;
  scopes: string[];
  capabilities: ShareCapabilities;
  degraded: string[];
  notice: string;
  recall_notice: string;
}

async function readShareError(res: Response): Promise<string> {
  const raw = await res.text().catch(() => "");
  if (!raw) return `HTTP ${res.status}`;
  try {
    const parsed = JSON.parse(raw) as { message?: unknown; detail?: unknown };
    const text = [parsed.message, parsed.detail].find((value) => typeof value === "string");
    return typeof text === "string" && text ? text : raw;
  } catch {
    return raw;
  }
}

async function shareTokenJson<T>(
  path: string,
  token: string,
  options: { method?: string; body?: unknown } = {},
): Promise<T> {
  const headers: Record<string, string> = token
    ? { Authorization: `Bearer ${token}` }
    : {};
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(`${API_BASE}${path}`, {
    method: options.method ?? "GET",
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  if (!res.ok) throw new Error(await readShareError(res));
  const body = (await res.json()) as { data?: T } & T;
  return body.data ?? body;
}

export const shareAPI = {
  list: (direction: "owned" | "received" | "all" = "all") =>
    apiClient<ShareContract[]>(`/share/contracts?direction=${direction}`),
  create: (body: ShareContractCreateBody) =>
    apiClient<ShareContract>("/share/contracts", { method: "POST", body }),
  accept: (id: string) =>
    apiClient<ShareContract>(
      `/share/contracts/${encodeURIComponent(id)}/accept`,
      { method: "POST" },
    ),
  reject: (id: string) =>
    apiClient<ShareContract>(
      `/share/contracts/${encodeURIComponent(id)}/reject`,
      { method: "POST" },
    ),
  revoke: (id: string, reason = "") =>
    apiClient<{ ok: boolean; revoked: boolean; contract: ShareContract }>(
      `/share/contracts/${encodeURIComponent(id)}/revoke`,
      { method: "POST", body: { reason } },
    ),
  rotateKey: (id: string, wrappedKey?: string) =>
    apiClient<{
      ok: boolean;
      contract: ShareContract;
      previous_version: number;
      key: { version: number; wrap_scheme: string };
      recall_notice: string;
    }>(`/share/contracts/${encodeURIComponent(id)}/keys/rotate`, {
      method: "POST",
      body: wrappedKey ? { wrapped_key: wrappedKey } : {},
    }),
  uploadCiphertext: (id: string, ciphertext: string) =>
    apiClient<{ ok: boolean; contract: ShareContract }>(
      `/share/contracts/${encodeURIComponent(id)}/ciphertext`,
      { method: "PUT", body: { ciphertext } },
    ),
  issueCapability: (
    id: string,
    body: { ttl_seconds?: number; device_id?: string; scopes?: string[] } = {},
  ) =>
    apiClient<ShareCapabilityResult>(
      `/share/contracts/${encodeURIComponent(id)}/capabilities`,
      { method: "POST", body },
    ),
  artifactAccess: async (id: string, token: string): Promise<ShareArtifactAccess> => {
    const res = await fetch(
      `${API_BASE}/share/access/contracts/${encodeURIComponent(id)}/artifact`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} },
    );
    if (!res.ok) throw new Error(await readShareError(res));
    const body = (await res.json()) as { data?: ShareArtifactAccess } & ShareArtifactAccess;
    return body.data ?? body;
  },
  projectAccess: async (id: string, token: string): Promise<ShareProjectAccess> => {
    const res = await fetch(
      `${API_BASE}/share/access/contracts/${encodeURIComponent(id)}/project`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} },
    );
    if (!res.ok) throw new Error(await readShareError(res));
    const body = (await res.json()) as { data?: ShareProjectAccess } & ShareProjectAccess;
    return body.data ?? body;
  },
  memoryAccess: async (id: string, token: string): Promise<ShareMemoryAccess> => {
    const res = await fetch(
      `${API_BASE}/share/access/contracts/${encodeURIComponent(id)}/memory`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} },
    );
    if (!res.ok) throw new Error(await readShareError(res));
    const body = (await res.json()) as { data?: ShareMemoryAccess } & ShareMemoryAccess;
    return body.data ?? body;
  },
  listNotes: (id: string) =>
    apiClient<ShareNotesResult>(
      `/share/contracts/${encodeURIComponent(id)}/notes`,
    ),
  createNote: (id: string, body: { kind: ShareNoteKind; body: string }) =>
    apiClient<ShareContractNote>(
      `/share/contracts/${encodeURIComponent(id)}/notes`,
      { method: "POST", body },
    ),
  resolveNote: (
    id: string,
    noteId: string,
    decision: "accepted" | "declined",
  ) =>
    apiClient<ShareContractNote>(
      `/share/contracts/${encodeURIComponent(id)}/notes/${encodeURIComponent(noteId)}/resolve`,
      { method: "POST", body: { decision } },
    ),
  agentTaskAccess: async (
    id: string,
    token: string,
  ): Promise<ShareAgentTaskAccess> => {
    const res = await fetch(
      `${API_BASE}/share/access/contracts/${encodeURIComponent(id)}/agent-task`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} },
    );
    if (!res.ok) throw new Error(await readShareError(res));
    const body = (await res.json()) as { data?: ShareAgentTaskAccess } & ShareAgentTaskAccess;
    return body.data ?? body;
  },
  downloadArtifact: async (id: string, token: string): Promise<Blob> => {
    const res = await fetch(
      `${API_BASE}/share/access/contracts/${encodeURIComponent(id)}/artifact/content`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} },
    );
    if (!res.ok) throw new Error(await readShareError(res));
    return res.blob();
  },
  listProposals: (id: string) =>
    apiClient<ShareProposalsResult>(
      `/share/contracts/${encodeURIComponent(id)}/proposals`,
    ),
  resolveProposal: (
    id: string,
    proposalId: string,
    decision: "accepted" | "declined",
  ) =>
    apiClient<ShareContractProposal>(
      `/share/contracts/${encodeURIComponent(id)}/proposals/${encodeURIComponent(proposalId)}/resolve`,
      { method: "POST", body: { decision } },
    ),
  submitProjectProposal: (
    id: string,
    token: string,
    body: { kind: ShareProposalKind; text: string },
  ) =>
    shareTokenJson<ShareContractProposal>(
      `/share/access/contracts/${encodeURIComponent(id)}/project/proposals`,
      token,
      { method: "POST", body },
    ),
  listProjectProposalsWithToken: (id: string, token: string) =>
    shareTokenJson<{ contract_id: string; proposals: ShareContractProposal[] }>(
      `/share/access/contracts/${encodeURIComponent(id)}/project/proposals`,
      token,
    ),
  submitTaskInput: (
    id: string,
    token: string,
    body: { text: string; request_id?: string },
  ) =>
    shareTokenJson<ShareTaskInputResult>(
      `/share/access/contracts/${encodeURIComponent(id)}/agent-task/inputs`,
      token,
      { method: "POST", body },
    ),
};
