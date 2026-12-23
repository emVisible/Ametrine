// src/api/share.ts
// 跨租户共享合同、密钥轮换与能力令牌 API 客户端。
import { apiClient } from "./client";

export type ShareMode = "trusted_local_node" | "e2ee_space";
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

export interface ShareContractCreateBody {
  grantee_tenant_id: number;
  resource_type?: "database";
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
};
