// src/types/knowledge.ts
// 知识库领域的响应类型。此前各页面一律用 `any`，字段名写错也不报错。
// 字段以后端 relation 模型为准（models.py 的 Database / Collection / Document / DocumentChunk）。

export type IndexStatus = "pending" | "indexed" | "failed";

export interface KbDatabase {
  id: number;
  name: string;
  description?: string | null;
  is_active?: boolean;
  tenant_id?: number | null;
  tenant_name?: string | null;
  collection_count?: number;
  document_count?: number;
  created_at?: string;
  can_write?: boolean;
  can_manage?: boolean;
}

export interface KbCollection {
  id: number;
  name: string;
  description?: string | null;
  database_id?: number;
  database_name?: string | null;
  document_count?: number;
  created_at?: string;
  inherit_acl?: boolean;
  can_write?: boolean;
  can_manage?: boolean;
}

export type KbDocumentStatus = "draft" | "active" | "superseded" | "archived";

export interface KbDocument {
  id: number;
  title: string;
  uploader?: string | null;
  collection_id?: number;
  created_at?: string;
  inherit_acl?: boolean;
  can_write?: boolean;
  can_manage?: boolean;
  doc_group_id?: string | null;
  version_label?: string | null;
  status?: KbDocumentStatus;
  valid_from?: string | null;
  valid_to?: string | null;
  source_url?: string | null;
  language?: string | null;
  domain?: string | null;
  tags?: string[];
  normalized_hash?: string | null;
  superseded_by?: string | null;
  supersedes_id?: string | null;
  /** 重分块后进入待复核的分块数（仅 manage 权限时返回非零） */
  acl_pending_review?: number;
  /** 原文还在不在盘上。服务端每次现算，不是存出来的列。
   *  false 意味着这篇永远无法重新切分或换 embedding 模型重索引。 */
  source_available?: boolean;
  meta?: {
    index_status?: IndexStatus;
    chunk_count?: number;
    /** 服务端只给异常类型名，细节留在 ametrine.log —— 所以这里不可能再出现连接串或绝对路径 */
    index_error_type?: string;
    sha256?: string;
    stored_path?: string;
    size_bytes?: number;
    embedding_model?: string;
  } | null;
}

export interface KbChunkAclAnchor {
  text_sha256?: string;
  pending_review?: boolean;
  reason?: string;
}

export interface KbChunk {
  id: number;
  doc_id?: number | string;
  content: string;
  created_at?: string;
  /** false = 停用：正文与向量都留着，但检索取不到它，因此不会进 prompt 与引用 */
  enabled?: boolean;
  /** false = 分块级独立 ACL（不继承文档权限） */
  inherit_acl?: boolean;
  acl_anchor?: KbChunkAclAnchor | null;
  section_path?: string | null;
  ordinal?: number | null;
  page?: number | null;
  content_hash?: string | null;
  can_write?: boolean;
  can_manage?: boolean;
}

export interface KbIngestJob {
  id: string;
  status: "pending" | "running" | "done" | "failed" | "cancelled";
  job_type: "upload" | "reindex" | "import" | "rebuild_collection" | string;
  collection_id: number;
  document_id?: string | null;
  filename?: string | null;
  attempts: number;
  max_attempts: number;
  can_retry?: boolean;
  last_error?: string | null;
  result?: Record<string, unknown>;
  payload?: Record<string, unknown>;
  available_at?: string | null;
  locked_at?: string | null;
  finished_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface KbReviewCandidate {
  id: string;
  collection_id: number;
  collection_name?: string | null;
  document_id: string;
  document_title?: string | null;
  matched_document_id?: string | null;
  matched_document_title?: string | null;
  matched_chunk_id?: number | null;
  kind: "near_duplicate" | "version_conflict" | string;
  score?: number | null;
  status: "pending" | "ignored" | "merged" | "superseded" | string;
  detail?: Record<string, unknown>;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface KbParserCapability {
  extension: string;
  available: boolean;
  missing: string[];
  hint: string;
}

export interface KbParserCapabilities {
  supported: string[];
  available: string[];
  unavailable: string[];
  parsers: KbParserCapability[];
}

export type AclResourceType =
  | "database"
  | "collection"
  | "document"
  | "chunk"
  | "workspace";
export type AclRelationLevel = "read" | "write" | "manage" | "owner";

export interface AclRelation {
  id: string;
  tenant_id: number;
  resource_type: AclResourceType;
  resource_id: string;
  relation: AclRelationLevel;
  subject_type: "user" | "group";
  subject_id: string;
  expires_at?: string | null;
  created_by?: number | null;
  created_at?: string | null;
  condition?: Record<string, unknown>;
}

export interface AclGroup {
  id: string;
  tenant_id: number;
  name: string;
  members: { user_id: number; name: string }[];
  created_at?: string | null;
}

export interface AclPrincipalUser {
  id: number;
  name: string;
  role: string;
  source: "member";
  is_active: boolean;
}

export interface AclPrincipals {
  tenant_id: number;
  users: AclPrincipalUser[];
  groups: AclGroup[];
}

export type ClassificationLevel =
  | "public"
  | "internal"
  | "confidential"
  | "restricted";

export interface AclResourceMeta {
  resource_type: AclResourceType;
  resource_id: string;
  tenant_id: number | null;
  inherit_acl: boolean | null;
  acl_anchor: Record<string, unknown>;
  pending_review: boolean;
  /** 资源自身存储的密级（database/collection/document）；chunk/workspace 为 null */
  classification?: ClassificationLevel | null;
  effective_classification?: ClassificationLevel | null;
  parent_classification?: ClassificationLevel | null;
  can_read: boolean;
  can_write: boolean;
  can_manage: boolean;
}

export interface PendingReviewChunk {
  document_id: string;
  chunk_id: number;
  resource_id: string;
  content: string;
  enabled: boolean;
  inherit_acl: boolean;
  acl_anchor: Record<string, unknown>;
}

export interface TenantRootPolicy {
  tenant_id: number;
  allowed_roots: string[] | null;
  inherit_server_roots: boolean;
  server_roots: string[];
  managed_root: string;
  max_roots: number;
}

export interface BreakGlassRequest {
  id: string;
  tenant_id: number;
  operator_user_id: number;
  scope_type: "tenant" | "database" | "workspace";
  scope_id?: string | null;
  reason: string;
  status: "pending" | "approved" | "denied";
  approved_by?: number | null;
  approved_at?: string | null;
  expires_at?: string | null;
  decision_note?: string | null;
  created_at?: string | null;
  meta?: Record<string, unknown>;
}

/** GET /relation/document/chunk/stats —— 每个文档现算的分块计数。
 *  刻意不读 document.meta.chunk_count：那是上传时写死的一次性数字，
 *  删过一块之后它不会自己变小。 */
export interface KbChunkStats {
  total: number;
  enabled: number;
}

export interface Tenant {
  id: number;
  name: string;
  database?: string | null;
  database_name?: string | null;
  member_count?: number;
}

/* ── GET /relation/tenant/overview ──────────────────────────────
   融合后的管理台一次取回四张表。原来的调用形状是「列租户 1 次 +
   每展开一个租户再要 1 次成员 + 每个人的授权又要 1 次」。          */

export interface TenantOverviewMember {
  user_id: number;
  name: string;
  role: string;
  clearance?: string;
  custom_role_id?: number | null;
  custom_role_name?: string | null;
  capabilities?: string[];
  joined_at: string | null;
  source: "member";
}

export interface TenantMemberInfo {
  user_id: number;
  name: string;
  role: string;
  clearance: string;
  custom_role_id: number | null;
  custom_role_name?: string | null;
  capabilities: string[];
  created_at?: string | null;
}

export interface TenantRoleInfo {
  id: number | null;
  tenant_id?: number;
  name: string;
  builtin: boolean;
  permissions: string[];
  created_by?: number | null;
  created_at?: string | null;
}

export interface TenantOverviewRow {
  id: number;
  name: string;
  member_count: number;
  owner_count: number;
  database: { id: number; name: string; collection_count: number } | null;
  members: TenantOverviewMember[];
}

export interface TenantOverviewDatabase {
  id: number;
  name: string;
  description: string | null;
  is_active: boolean;
  collection_count: number;
  tenant_id: number | null;
}

export interface TenantOverviewGrant {
  user_id: number;
  database_id: number;
  database_name: string | null;
  can_read: boolean;
  can_write: boolean;
  can_manage: boolean;
}

/** 总览里的用户行带上了配额字段：折叠面板里就地编辑角色/配额，
    不需要再为每个人回查 /user/{id}，面板才真的能只发一次请求。 */
export interface TenantOverviewUser {
  id: number;
  name: string;
  role_id: number;
  is_active: boolean;
  email?: string | null;
  tenant_id?: number | null;
  last_login_at?: string | null;
  daily_token_limit?: number | null;
  daily_token_used?: number | null;
  monthly_token_limit?: number | null;
  monthly_token_used?: number | null;
  total_token_used?: number | null;
}

export interface TenantOverview {
  tenants: TenantOverviewRow[];
  databases: TenantOverviewDatabase[];
  grants: TenantOverviewGrant[];
  users: TenantOverviewUser[];
  unaffiliated_user_count: number;
}
