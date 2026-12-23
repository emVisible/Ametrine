// src/api/tenant.ts
import { apiClient } from "./client";
import type {
  Tenant,
  TenantMemberInfo,
  TenantOverview,
  TenantRoleInfo,
  TenantRootPolicy,
} from "../types/knowledge";

export const tenantAPI = {
  getAll: () => apiClient<Tenant[]>("/relation/tenant/all"),
  /** 融合面板的唯一数据源：租户 × 成员 × 知识库 × 授权，一次请求 */
  getOverview: () => apiClient<TenantOverview>("/relation/tenant/overview"),
  create: (data: { name: string }) =>
    apiClient<Tenant>("/relation/tenant/create", { method: "POST", body: data }),
  delete: (id: number) =>
    apiClient<{ message: string }>(`/relation/tenant/${id}`, { method: "DELETE" }),
  addMember: (tenantId: number, userId: number, role = "member") =>
    apiClient(`/relation/tenant/${tenantId}/members/${userId}`, {
      method: "POST",
      body: { role },
    }),
  removeMember: (tenantId: number, userId: number) =>
    apiClient(`/relation/tenant/${tenantId}/members/${userId}`, {
      method: "DELETE",
    }),
  getMembers: (tenantId: number) =>
    apiClient<TenantMemberInfo[]>(`/relation/tenant/${tenantId}/members`),
  updateMember: (
    tenantId: number,
    userId: number,
    body: {
      role?: string;
      clearance?: string;
      custom_role_id?: number | null;
    },
  ) =>
    apiClient<TenantMemberInfo>(
      `/relation/tenant/${tenantId}/members/${userId}`,
      { method: "PATCH", body },
    ),
  getRoles: (tenantId: number) =>
    apiClient<TenantRoleInfo[]>(`/relation/tenant/${tenantId}/roles`),
  createRole: (
    tenantId: number,
    body: { name: string; permissions: string[] },
  ) =>
    apiClient<TenantRoleInfo>(`/relation/tenant/${tenantId}/roles`, {
      method: "POST",
      body,
    }),
  updateRole: (
    tenantId: number,
    roleId: number,
    body: { name?: string; permissions?: string[] },
  ) =>
    apiClient<TenantRoleInfo>(
      `/relation/tenant/${tenantId}/roles/${roleId}`,
      { method: "PATCH", body },
    ),
  deleteRole: (tenantId: number, roleId: number) =>
    apiClient<{ message: string }>(
      `/relation/tenant/${tenantId}/roles/${roleId}`,
      { method: "DELETE" },
    ),
  getRootPolicy: (tenantId: number) =>
    apiClient<TenantRootPolicy>(`/relation/tenant/${tenantId}/root-policy`),
  setRootPolicy: (tenantId: number, allowedRoots: string[] | null) =>
    apiClient<TenantRootPolicy>(`/relation/tenant/${tenantId}/root-policy`, {
      method: "PUT",
      body: { allowed_roots: allowedRoots },
    }),
};
