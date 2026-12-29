// src/api/rag.ts
// 知识库资源的 HTTP 边界。返回类型集中在这里，页面层不再到处 `any`。
import useAuthStore from "../stores/useAuthStore";
import { t } from "../i18n";
import { apiClient } from "./client";
import { API_BASE } from "./base";
import type {
  KbChunk,
  KbChunkStats,
  KbCollection,
  KbDatabase,
  KbDocument,
  KbIngestJob,
  KbParserCapabilities,
  KbReviewCandidate,
} from "../types/knowledge";

export interface RecallHit {
  doc_id: string;
  document_title: string | null;
  chunk_id: number;
  relevance_score: number | null;
  text: string | null;
  version_label?: string | null;
  status?: string | null;
  valid_from?: string | null;
  valid_to?: string | null;
  domain?: string | null;
  language?: string | null;
  source_url?: string | null;
  section_path?: string | null;
  ordinal?: number | null;
  page?: number | null;
}

export interface RecallTrace {
  queries?: string[];
  rounds?: number;
  candidates?: number;
  vector_candidates?: number;
  lexical_candidates?: number;
  returned?: number;
  degraded?: string | null;
  elapsed_ms?: number;
  strategy?: string;
  rerank?: boolean;
  filter?: {
    status?: string | null;
    as_of?: string | null;
    domain?: string | null;
    language?: string | null;
    doc_group_id?: string | null;
  };
}

export interface RecallResult {
  mode: "rerank" | "vector";
  candidate_count: number;
  returned: number;
  results: RecallHit[];
  trace?: RecallTrace;
  degraded?: string | null;
}

export interface DocumentMetadataBody {
  doc_group_id?: string | null;
  version_label?: string | null;
  status?: "draft" | "active" | "superseded" | "archived";
  valid_from?: string | null;
  valid_to?: string | null;
  source_url?: string | null;
  language?: string | null;
  domain?: string | null;
  tags?: string[];
}

export interface UploadMetadataFields {
  doc_group_id?: string;
  version_label?: string;
  valid_from?: string;
  valid_to?: string;
  source_url?: string;
  language?: string;
  domain?: string;
  tags?: string;
}

export interface BatchUploadResult {
  batch_id: string;
  jobs: KbIngestJob[];
  errors: { filename: string; status: number; detail: string }[];
}

async function multipartPost<T>(endpoint: string, formData: FormData): Promise<T> {
  const token = useAuthStore.getState().token;
  const response = await fetch(`${API_BASE}${endpoint}`, {
    method: "POST",
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    body: formData,
  });
  if (response.status === 401) {
    useAuthStore.getState().logout();
    window.location.href = "/login";
    throw new Error(t("errors.unauthorized"));
  }
  if (!response.ok) {
    const error = await response
      .json()
      .catch(() => ({ detail: `HTTP ${response.status}` }));
    const detail = Array.isArray(error.detail)
      ? error.detail.map((x: { msg?: string }) => x.msg).filter(Boolean).join("; ")
      : error.detail;
    throw new Error(detail || error.message || t("errors.uploadFailed"));
  }
  const result = await response.json();
  return result.data ?? result;
}

function appendUploadMeta(formData: FormData, meta?: UploadMetadataFields) {
  if (!meta) return;
  for (const key of [
    "doc_group_id",
    "version_label",
    "valid_from",
    "valid_to",
    "source_url",
    "language",
    "domain",
    "tags",
  ] as const) {
    const value = meta[key];
    if (value) formData.append(key, value);
  }
}

export const databaseAPI = {
  getAll: () => apiClient<KbDatabase[]>("/relation/database/all"),
  getMine: () => apiClient<KbDatabase[]>("/relation/database/mine"),
  get: (name: string) =>
    apiClient<KbDatabase | null>(
      `/relation/database/get?name=${encodeURIComponent(name)}`,
    ),
  create: (data: {
    name: string;
    description?: string;
    tenant_id?: number | null;
  }) => apiClient<KbDatabase>("/relation/database/create", { method: "POST", body: data }),
  delete: (name: string) =>
    apiClient<{ message: string }>(
      `/relation/database/delete?name=${encodeURIComponent(name)}`,
      { method: "DELETE" },
    ),
};

export const collectionAPI = {
  getAll: () => apiClient<KbCollection[]>("/relation/collection/all"),
  getByDatabase: (database_id: number) =>
    apiClient<KbCollection[]>(
      `/relation/collection/all/specific?database_id=${database_id}`,
    ),
  get: (collection_name: string) =>
    apiClient<KbCollection | null>(
      `/relation/collection/get?collection_name=${encodeURIComponent(collection_name)}`,
    ),
  create: (data: {
    name: string;
    database_id: number;
    description?: string;
  }) => apiClient<KbCollection>("/relation/collection/create", { method: "POST", body: data }),
};

export const documentAPI = {
  /**
   * 检索预览（命中测试）：统一走 RetrievalService，只跑检索与重排，不调用大模型。
   */
  recall: (body: {
    collection_name: string;
    database_name: string;
    query: string;
    top_k: number;
    rerank: boolean;
    status?: string | null;
    domain?: string | null;
    language?: string | null;
    as_of?: string | null;
    deep?: boolean;
  }) =>
    apiClient<RecallResult>("/relation/document/recall", { method: "POST", body }),
  remove: (documentId: string) =>
    apiClient<{ message: string; removed_file: boolean }>(
      `/relation/document/${documentId}`,
      { method: "DELETE" },
    ),
  /** 同步上传（兼容旧入口）。新界面走异步任务 enqueueUpload。 */
  upload: async (
    file: File,
    collectionName: string,
    databaseName: string,
    meta?: UploadMetadataFields,
  ): Promise<{
    document_id: string;
    filename: string;
    chunk_count: number;
    status: string;
  }> => {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("collection_name", collectionName);
    formData.append("database_name", databaseName);
    appendUploadMeta(formData, meta);
    return multipartPost("/relation/document/upload", formData);
  },
  enqueueUpload: (
    file: File,
    collectionName: string,
    databaseName: string,
    meta?: UploadMetadataFields,
  ) => {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("collection_name", collectionName);
    formData.append("database_name", databaseName);
    appendUploadMeta(formData, meta);
    return multipartPost<KbIngestJob>("/relation/document/upload-jobs", formData);
  },
  enqueueBatchUpload: (
    files: File[],
    collectionName: string,
    databaseName: string,
    meta?: UploadMetadataFields,
  ) => {
    const formData = new FormData();
    formData.append("collection_name", collectionName);
    formData.append("database_name", databaseName);
    for (const file of files) formData.append("files", file);
    appendUploadMeta(formData, meta);
    return multipartPost<BatchUploadResult>("/relation/document/batch-upload", formData);
  },
  enqueueReindex: (documentId: string) =>
    apiClient<KbIngestJob>(`/relation/document/${documentId}/reindex-jobs`, {
      method: "POST",
    }),
  listJobs: (params: { collection_id?: number; status?: string; job_type?: string; limit?: number } = {}) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null && value !== "") query.set(key, String(value));
    }
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return apiClient<KbIngestJob[]>(`/relation/document/jobs${suffix}`);
  },
  cancelJob: (jobId: string) =>
    apiClient<KbIngestJob>(`/relation/document/jobs/${jobId}/cancel`, { method: "POST" }),
  retryJob: (jobId: string) =>
    apiClient<KbIngestJob>(`/relation/document/jobs/${jobId}/retry`, { method: "POST" }),
  listReviews: (params: { collection_id?: number; status?: string; kind?: string } = {}) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null && value !== "") query.set(key, String(value));
    }
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return apiClient<KbReviewCandidate[]>(`/relation/document/reviews${suffix}`);
  },
  resolveReview: (reviewId: string, action: "ignore" | "merge" | "supersede", note?: string) =>
    apiClient<KbReviewCandidate>(`/relation/document/reviews/${reviewId}/resolve`, {
      method: "POST",
      body: { action, note: note ?? null },
    }),
  parserCapabilities: () => apiClient<KbParserCapabilities>("/relation/document/parsers"),
  updateMetadata: (documentId: string, body: DocumentMetadataBody) =>
    apiClient<KbDocument>(`/relation/document/${documentId}/metadata`, {
      method: "PATCH",
      body,
    }),
  activateVersion: (documentId: string) =>
    apiClient<KbDocument>(`/relation/document/${documentId}/activate`, {
      method: "POST",
    }),
  listVersions: (documentId: string) =>
    apiClient<{ doc_group_id: string; items: KbDocument[] }>(
      `/relation/document/${documentId}/versions`,
    ),
  getAll: () => apiClient<KbDocument[]>("/relation/document/all"),
  getByCollection: (collection_id: number) =>
    apiClient<KbDocument[]>(
      `/relation/document/collection?collection_id=${collection_id}`,
    ),
  get: (document_id: string) =>
    apiClient<KbDocument | null>(
      `/relation/document/get?document_id=${encodeURIComponent(document_id)}`,
    ),
  getChunks: (doc_id: string) =>
    apiClient<KbChunk[]>(`/relation/document/chunk?doc_id=${doc_id}`),
  chunkStats: (collection_id: number) =>
    apiClient<Record<string, KbChunkStats>>(
      `/relation/document/chunk/stats?collection_id=${collection_id}`,
    ),

  /* ── 分块级控制 ─────────────────────────────────────────────── */
  setChunkEnabled: (doc_id: string, chunk_id: number, enabled: boolean) =>
    apiClient<{ chunk_id: number; enabled: boolean }>(
      `/relation/document/chunk/${doc_id}/${chunk_id}/enabled`,
      { method: "PATCH", body: { enabled } },
    ),
  setDocumentEnabled: (document_id: string, enabled: boolean) =>
    apiClient<{ document_id: string; enabled: boolean; changed: number }>(
      `/relation/document/${document_id}/enabled`,
      { method: "PATCH", body: { enabled } },
    ),
  updateChunk: (doc_id: string, chunk_id: number, content: string) =>
    apiClient<{ chunk_id: number; changed: boolean; enabled: boolean }>(
      `/relation/document/chunk/${doc_id}/${chunk_id}`,
      { method: "PUT", body: { content } },
    ),
  deleteChunk: (doc_id: string, chunk_id: number) =>
    apiClient<{ message: string; chunk_id: number }>(
      `/relation/document/chunk/${doc_id}/${chunk_id}`,
      { method: "DELETE" },
    ),
};
