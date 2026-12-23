// src/api/device.ts
// 统一设备身份与能力令牌 API：设备注册/公钥轮换/吊销、cap_ 令牌签发/查询/撤销。
import { apiClient } from "./client";

export type DeviceKind = "desktop" | "mobile" | "runtime" | "agent";
export type DeviceTrust = "trusted" | "standard" | "limited";

export interface DeviceInfo {
  id: string;
  user_id: number;
  name: string;
  kind: DeviceKind;
  key_version: number;
  has_public_key: boolean;
  public_key?: string | null;
  trust_level: DeviceTrust;
  status: "active" | "revoked" | string;
  created_at: string | null;
  updated_at: string | null;
  last_seen_at: string | null;
  revoked_at: string | null;
}

export interface CapabilityGrantInfo {
  jti: string;
  user_id: number;
  tenant_id: number | null;
  device_id: string | null;
  workspace_id: string | null;
  session_id: string | null;
  parent_jti: string | null;
  audience: string;
  scopes: string[];
  act: Record<string, unknown>[];
  acl_epoch: number;
  issued_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  revoke_reason: string | null;
}

export interface CapabilityIssued {
  token: string;
  jti: string;
  expires_at: string;
  tenant_id: number | null;
  device_id: string | null;
  workspace_id: string | null;
  session_id: string | null;
  audience: string;
  scopes: string[];
  act: Record<string, unknown>[];
  acl_epoch: number;
}

export const deviceAPI = {
  list: (includeRevoked = false) =>
    apiClient<DeviceInfo[]>(
      `/devices?include_revoked=${includeRevoked ? "true" : "false"}`,
    ),
  register: (body: {
    name: string;
    kind: DeviceKind;
    trust_level?: DeviceTrust;
    public_key?: string | null;
  }) => apiClient<DeviceInfo>("/devices", { method: "POST", body }),
  rotateKey: (deviceId: string, publicKey: string) =>
    apiClient<DeviceInfo>(
      `/devices/${encodeURIComponent(deviceId)}/keys`,
      { method: "POST", body: { public_key: publicKey } },
    ),
  revoke: (deviceId: string) =>
    apiClient<{ ok: boolean; id: string; revoked_at: string }>(
      `/devices/${encodeURIComponent(deviceId)}`,
      { method: "DELETE" },
    ),
};

export const capabilityAPI = {
  list: (includeRevoked = false) =>
    apiClient<CapabilityGrantInfo[]>(
      `/capabilities?include_revoked=${includeRevoked ? "true" : "false"}`,
    ),
  issue: (body: {
    audience: string;
    scopes: string[];
    ttl_seconds: number;
    device_id?: string | null;
  }) => apiClient<CapabilityIssued>("/capabilities", { method: "POST", body }),
  revoke: (jti: string) =>
    apiClient<{ ok: boolean; jti: string; revoked: boolean }>(
      `/capabilities/${encodeURIComponent(jti)}`,
      { method: "DELETE" },
    ),
};
