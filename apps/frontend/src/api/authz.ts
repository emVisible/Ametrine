// src/api/authz.ts
// 资源 ACL / 授权组 / break-glass 的 HTTP 边界；页面不直接拼 endpoint。
import { apiClient } from "./client";
import type {
  AclGroup,
  AclPrincipals,
  AclRelation,
  AclRelationLevel,
  AclResourceMeta,
  AclResourceType,
  BreakGlassRequest,
  PendingReviewChunk,
} from "../types/knowledge";

export interface GrantRelationBody {
  resource_type: AclResourceType;
  resource_id: string;
  relation: AclRelationLevel;
  subject_type: "user" | "group";
  subject_id: string;
  expires_at?: string | null;
}

export const authzAPI = {
  resource: (resourceType: AclResourceType, resourceId: string) =>
    apiClient<AclResourceMeta>(
      `/authz/resource?resource_type=${encodeURIComponent(resourceType)}&resource_id=${encodeURIComponent(resourceId)}`,
    ),
  relations: (resourceType: AclResourceType, resourceId: string) =>
    apiClient<AclRelation[]>(
      `/authz/relations?resource_type=${encodeURIComponent(resourceType)}&resource_id=${encodeURIComponent(resourceId)}`,
    ),
  grant: (body: GrantRelationBody) =>
    apiClient<AclRelation>("/authz/relations", { method: "POST", body }),
  revoke: (relationId: string) =>
    apiClient<{ ok: boolean }>(`/authz/relations/${relationId}`, {
      method: "DELETE",
    }),
  setClassification: (
    resourceType: "database" | "collection" | "document",
    resourceId: string,
    classification: string,
  ) =>
    apiClient<{
      resource_type: string;
      resource_id: string;
      classification: string;
      effective_classification: string;
    }>("/authz/classification", {
      method: "PATCH",
      body: {
        resource_type: resourceType,
        resource_id: resourceId,
        classification,
      },
    }),
  setInherit: (
    resourceType: "collection" | "document" | "chunk",
    resourceId: string,
    inheritAcl: boolean,
  ) =>
    apiClient<{
      ok: boolean;
      resource_type: string;
      resource_id: string;
      inherit_acl: boolean;
    }>("/authz/inherit", {
      method: "PATCH",
      body: {
        resource_type: resourceType,
        resource_id: resourceId,
        inherit_acl: inheritAcl,
      },
    }),
  principals: (tenantId: number) =>
    apiClient<AclPrincipals>(`/authz/principals?tenant_id=${tenantId}`),
  createGroup: (tenantId: number, name: string) =>
    apiClient<{ id: string; tenant_id: number; name: string }>("/authz/groups", {
      method: "POST",
      body: { tenant_id: tenantId, name },
    }),
  deleteGroup: (groupId: string) =>
    apiClient<{ ok: boolean }>(`/authz/groups/${groupId}`, { method: "DELETE" }),
  addGroupMember: (groupId: string, userId: number) =>
    apiClient<{ ok: boolean; added: boolean }>(`/authz/groups/${groupId}/members`, {
      method: "POST",
      body: { user_id: userId },
    }),
  removeGroupMember: (groupId: string, userId: number) =>
    apiClient<{ ok: boolean; removed: boolean }>(
      `/authz/groups/${groupId}/members/${userId}`,
      { method: "DELETE" },
    ),
  pendingReview: (documentId: string) =>
    apiClient<PendingReviewChunk[]>(
      `/authz/pending-review?document_id=${encodeURIComponent(documentId)}`,
    ),
  listBreakGlass: (tenantId?: number | null) =>
    apiClient<BreakGlassRequest[]>(
      tenantId != null
        ? `/authz/break-glass?tenant_id=${tenantId}`
        : "/authz/break-glass",
    ),
  requestBreakGlass: (body: {
    tenant_id: number;
    reason: string;
    scope_type: "tenant" | "database" | "workspace";
    scope_id?: string | null;
    duration_minutes?: number;
  }) =>
    apiClient<BreakGlassRequest>("/authz/break-glass", {
      method: "POST",
      body,
    }),
  decideBreakGlass: (
    requestId: string,
    body: { approve: boolean; note?: string; ttl_minutes?: number },
  ) =>
    apiClient<BreakGlassRequest>(`/authz/break-glass/${requestId}/decide`, {
      method: "POST",
      body,
    }),
};

export type { AclGroup };
