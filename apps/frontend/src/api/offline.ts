// src/api/offline.ts
// 个人离线授权包、离线文档/冲突、租户密钥与加密备份 API。
import { apiClient, apiClientBlob } from "./client";

export type OfflinePackStatus = "active" | "stale" | "expired" | "revoked";

export interface OfflinePack {
  jti: string;
  user_id: number;
  tenant_id: number;
  device_id: string | null;
  scopes: string[];
  acl_epoch: number;
  issued_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  revoke_reason: string | null;
  status: OfflinePackStatus;
  meta: Record<string, unknown>;
}

export interface OfflineDoc {
  id: string;
  tenant_id: number;
  owner_user_id: number;
  title: string;
  body: string;
  tags: string[];
  revisions: Record<string, string>;
  created_at: string | null;
  updated_at: string | null;
}

export interface OfflineConflict {
  op_id: string;
  doc_id: string;
  replica_id: string;
  field: string | null;
  value: unknown;
  base_op_id: string | null;
  reason: string | null;
  conflict: Record<string, unknown>;
  received_at: string | null;
  resolved_at: string | null;
  resolution: string | null;
}

export interface OfflinePackIssued {
  pack: string;
  jti: string;
  tenant_id: number;
  device_id: string | null;
  scopes: string[];
  acl_epoch: number;
  issued_at: string;
  expires_at: string;
  ttl_seconds: number;
  snapshot?: { tenant_id: number; acl_epoch: number; docs: OfflineDoc[] };
}

export interface OfflineSyncOp {
  op_id: string;
  doc_id: string;
  replica_id: string;
  kind?: "create" | "set";
  field?: "title" | "body" | "tags";
  value: unknown;
  base_op_id?: string | null;
  clock?: number | null;
}

export interface OfflineSyncConflict {
  op_id: string;
  doc_id: string;
  field: string | null;
  current_value?: unknown;
  current_op_id?: string | null;
  incoming_value?: unknown;
  base_op_id?: string | null;
  reason?: string | null;
}

export interface OfflineSyncResult {
  ok: boolean;
  pack: { jti: string; tenant_id: number; acl_epoch: number; expires_at: string };
  counts: {
    accepted: number;
    duplicates: number;
    conflicts: number;
    rejected: number;
  };
  accepted: string[];
  duplicates: string[];
  conflicts: OfflineSyncConflict[];
  rejected: { op_id: string; reason: string }[];
  docs: OfflineDoc[];
}

export interface OfflineKeyVersion {
  version: number;
  status: string;
  created_at: string | null;
  retired_at: string | null;
}

export interface OfflineKeyInfo {
  tenant_id: number;
  initialized: boolean;
  active_version: number | null;
  spaces: string[];
  versions: OfflineKeyVersion[];
  note: string;
  rotated_to?: number;
}

export interface OfflineBackup {
  name: string;
  bytes: number;
  tenant_id: number;
  key_version: number;
  created_at: string | null;
  cipher: string | null;
  space: string | null;
  ciphertext_sha256: string | null;
  counts?: { ledger_rows: number; docs: number; has_house: boolean };
  error?: string;
}

export interface OfflineBackupVerify {
  ok: boolean;
  name: string;
  tenant_id: number;
  key_version: number;
  space: string;
  exported_at: string | null;
  ledger_rows: number;
  docs: number;
  has_house: boolean;
}

export interface OfflineOverview {
  tenant_id: number;
  packs: OfflinePack[];
  docs: OfflineDoc[];
  conflicts: OfflineConflict[];
  key: OfflineKeyInfo;
  backups: OfflineBackup[];
  limits: {
    default_ttl_seconds: number;
    max_ttl_seconds: number;
    allowed_scopes: string[];
  };
  server_time: string;
}

export const offlineAPI = {
  overview: () => apiClient<OfflineOverview>("/offline/overview"),
  createPack: (body: {
    ttl_seconds: number;
    include_snapshot?: boolean;
    device_id?: string;
    scopes?: string[];
  }) => apiClient<OfflinePackIssued>("/offline/packs", { method: "POST", body }),
  revokePack: (jti: string) =>
    apiClient<{ ok: boolean; jti: string; revoked: boolean }>(
      `/offline/packs/${encodeURIComponent(jti)}`,
      { method: "DELETE" },
    ),
  createDoc: (body: { title: string; body: string; tags?: string[] }) =>
    apiClient<OfflineDoc>("/offline/docs", { method: "POST", body }),
  sync: (pack: string, ops: OfflineSyncOp[]) =>
    apiClient<OfflineSyncResult>("/offline/sync", {
      method: "POST",
      body: { pack, ops },
      preserveSession: true,
    }),
  resolveConflict: (opId: string, action: "keep_current" | "apply_offline") =>
    apiClient<{ resolution: string; doc: OfflineDoc | null }>(
      `/offline/conflicts/${encodeURIComponent(opId)}/resolve`,
      { method: "POST", body: { action } },
    ),
  rotateKey: () =>
    apiClient<OfflineKeyInfo>("/offline/keys/rotate", { method: "POST" }),
  createBackup: () =>
    apiClient<OfflineBackup>("/offline/backups", { method: "POST" }),
  downloadBackup: (name: string) =>
    apiClientBlob(`/offline/backups/${encodeURIComponent(name)}`),
  verifyBackup: (name: string) =>
    apiClient<OfflineBackupVerify>(
      `/offline/backups/${encodeURIComponent(name)}/verify`,
    ),
};
