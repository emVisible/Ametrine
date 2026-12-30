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
};
