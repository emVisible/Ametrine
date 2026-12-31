import { apiClient } from "./client";

export type AgentRole = "default" | "companion";
export type AgentStatus = "active" | "archived";
export type DelegationStatus = "active" | "revoked" | "expired";

export interface AgentCard {
  id: string;
  name: string;
  role: AgentRole;
  status: AgentStatus;
  tenant_id: number;
  allowed_scopes: string[];
  allowed_audiences: string[];
  max_ttl_seconds: number;
  tagline: string;
  color: string;
  card_sha256: string;
  active_delegations: number;
  mcp?: {
    endpoint: string;
    transport: string;
    protocol: string;
    protocol_version: string;
    tools: { name: string; required_scope: string | null }[];
  };
}

export interface A2aPublication {
  id: string;
  public_id: string;
  agent_id: string;
  name: string;
  enabled: boolean;
  allow_requests: boolean;
  card_url: string;
  card_well_known_url: string;
  rpc_url: string;
  public_keys_url: string;
  public_keys_well_known_url: string;
  key_id: string;
  signature_algorithm: string;
  card_sha256: string;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface A2aInboundRequest {
  id: string;
  public_id: string;
  agent_id: string;
  text: string;
  sender_label: string;
  status: "pending" | "accepted" | "rejected" | "dispatched";
  decision_note: string;
  pa_task_id?: string | null;
  pa_task_stage?: string | null;
  created_at?: string | null;
  decided_at?: string | null;
  dispatched_at?: string | null;
}

export interface A2aRequestsResult {
  items: A2aInboundRequest[];
  total: number;
  counts: {
    pending: number;
    accepted: number;
    rejected: number;
    dispatched: number;
    total: number;
  };
}

export interface A2aPublicationsResult {
  items: A2aPublication[];
  total: number;
  key_id: string;
}

export interface AgentActEntry {
  type: string;
  id: string;
}

export interface AgentDelegation {
  jti: string;
  agent_id: string;
  user_id?: number;
  tenant_id?: number | null;
  workspace_id?: string | null;
  session_id?: string | null;
  parent_jti?: string | null;
  audience: string;
  scopes: string[];
  act: AgentActEntry[];
  status: DelegationStatus;
  issued_at?: string | null;
  expires_at?: string | null;
  revoked_at?: string | null;
  revoke_reason?: string | null;
  reason?: string;
}

export interface AgentDelegationIssued {
  token: string;
  jti: string;
  agent_id: string;
  tenant_id: number;
  audience: string;
  scopes: string[];
  act: AgentActEntry[];
  expires_at: string;
  workspace_id: string | null;
  session_id: string | null;
  parent_jti: string | null;
  card_sha256: string;
}

export interface AgentDelegationInput {
  scopes: string[];
  audience?: string;
  ttl_seconds: number;
  workspace_id?: string | null;
  session_id?: string | null;
  parent_jti?: string | null;
  reason?: string;
}

export const agentsAPI = {
  list: () => apiClient<{ items: AgentCard[]; total: number }>("/agents"),
  get: (agentId: string) =>
    apiClient<AgentCard>(`/agents/${encodeURIComponent(agentId)}`),
  listDelegations: (agentId: string, includeRevoked = false) =>
    apiClient<{ items: AgentDelegation[]; total: number }>(
      `/agents/${encodeURIComponent(agentId)}/delegations?include_revoked=${includeRevoked ? "true" : "false"}`,
    ),
  issueDelegation: (agentId: string, body: AgentDelegationInput) =>
    apiClient<AgentDelegationIssued>(
      `/agents/${encodeURIComponent(agentId)}/delegations`,
      { method: "POST", body },
    ),
  revokeDelegation: (agentId: string, jti: string) =>
    apiClient<{ ok: boolean; agent_id: string; jti: string; revoked: boolean }>(
      `/agents/${encodeURIComponent(agentId)}/delegations/${encodeURIComponent(jti)}`,
      { method: "DELETE" },
    ),
  revokeAllDelegations: (agentId: string) =>
    apiClient<{ ok: boolean; agent_id: string; revoked: number }>(
      `/agents/${encodeURIComponent(agentId)}/delegations`,
      { method: "DELETE" },
    ),
  listA2aPublications: () =>
    apiClient<A2aPublicationsResult>("/a2a/publications"),
  publishA2a: (agentId: string) =>
    apiClient<A2aPublication>("/a2a/publications", {
      method: "POST",
      body: { agent_id: agentId },
    }),
  disableA2aPublication: (publicationId: string) =>
    apiClient<A2aPublication>(
      `/a2a/publications/${encodeURIComponent(publicationId)}`,
      { method: "DELETE" },
    ),
  updateA2aPublication: (
    publicationId: string,
    body: { allow_requests: boolean },
  ) =>
    apiClient<A2aPublication>(
      `/a2a/publications/${encodeURIComponent(publicationId)}`,
      { method: "PATCH", body },
    ),
  listA2aRequests: (params: { status?: string; public_id?: string } = {}) => {
    const query = new URLSearchParams();
    if (params.status) query.set("status", params.status);
    if (params.public_id) query.set("public_id", params.public_id);
    const suffix = query.toString();
    return apiClient<A2aRequestsResult>(
      `/a2a/requests${suffix ? `?${suffix}` : ""}`,
    );
  },
  acceptA2aRequest: (requestId: string, note = "") =>
    apiClient<A2aInboundRequest>(
      `/a2a/requests/${encodeURIComponent(requestId)}/accept`,
      { method: "POST", body: { note } },
    ),
  rejectA2aRequest: (requestId: string, note = "") =>
    apiClient<A2aInboundRequest>(
      `/a2a/requests/${encodeURIComponent(requestId)}/reject`,
      { method: "POST", body: { note } },
    ),
  dispatchA2aRequest: (requestId: string, body: { workspace_id?: string } = {}) =>
    apiClient<A2aInboundRequest>(
      `/a2a/requests/${encodeURIComponent(requestId)}/dispatch`,
      { method: "POST", body },
    ),
  startA2aRequest: (requestId: string) =>
    apiClient<A2aInboundRequest>(
      `/a2a/requests/${encodeURIComponent(requestId)}/start`,
      { method: "POST" },
    ),
};
