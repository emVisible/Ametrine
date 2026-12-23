// src/utils/offlineQueue.ts
// 浏览器本地离线队列：缓存授权包快照、把字段编辑转成 op-log、同步后合并服务端结果。
// 纯函数集中在此，便于单测；localStorage 读写失败（隐私模式）静默降级为内存态。
import type {
  OfflineDoc,
  OfflinePackIssued,
  OfflineSyncConflict,
  OfflineSyncResult,
} from "../api/offline";

export type OfflineDocField = "title" | "body" | "tags";

export interface PendingOfflineOp {
  op_id: string;
  doc_id: string;
  replica_id: string;
  kind: "set";
  field: OfflineDocField;
  value: string | string[];
  base_op_id: string | null;
}

export interface LocalOfflineState {
  version: 1;
  replicaId: string;
  pack: string;
  jti: string;
  tenantId: number;
  aclEpoch: number;
  expiresAt: string;
  docs: OfflineDoc[];
  pending: PendingOfflineOp[];
}

function storageKey(userId: number) {
  return `ametrine.offline.v1.${userId}`;
}

function defaultStorage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

export function newLocalId(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

export function loadLocalState(
  userId: number | undefined,
  storage: Storage | null = defaultStorage(),
): LocalOfflineState | null {
  if (!userId || !storage) return null;
  try {
    const raw = storage.getItem(storageKey(userId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as LocalOfflineState;
    if (
      parsed?.version !== 1 ||
      typeof parsed.pack !== "string" ||
      !Array.isArray(parsed.docs) ||
      !Array.isArray(parsed.pending)
    ) {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

export function saveLocalState(
  userId: number | undefined,
  state: LocalOfflineState | null,
  storage: Storage | null = defaultStorage(),
) {
  if (!userId || !storage) return;
  try {
    if (state === null) storage.removeItem(storageKey(userId));
    else storage.setItem(storageKey(userId), JSON.stringify(state));
  } catch {
    /* 存储满或隐私模式：保留内存态，不阻断编辑 */
  }
}

function cloneDoc(doc: OfflineDoc): OfflineDoc {
  return {
    ...doc,
    tags: [...(doc.tags ?? [])],
    revisions: { ...(doc.revisions ?? {}) },
  };
}

export function normalizeTags(raw: string[]): string[] {
  const out: string[] = [];
  for (const item of raw) {
    const tag = item.trim();
    if (!tag || out.includes(tag)) continue;
    out.push(tag);
  }
  return out;
}

export function rebaseDocs(
  docs: OfflineDoc[],
  pending: PendingOfflineOp[],
): OfflineDoc[] {
  const byId = new Map(docs.map((doc) => [doc.id, cloneDoc(doc)]));
  for (const op of pending) {
    const doc = byId.get(op.doc_id);
    if (!doc) continue;
    const base = doc.revisions?.[op.field] ?? null;
    if (base === (op.base_op_id ?? null)) {
      if (op.field === "tags") doc.tags = [...(op.value as string[])];
      else doc[op.field] = String(op.value);
      doc.revisions = { ...(doc.revisions ?? {}), [op.field]: op.op_id };
    }
  }
  return [...byId.values()];
}

export function createPackState(
  issued: OfflinePackIssued,
  previous: LocalOfflineState | null,
): LocalOfflineState {
  const replicaId = previous?.replicaId ?? newLocalId();
  const pending = previous?.pending ?? [];
  const docs = rebaseDocs(issued.snapshot?.docs ?? [], pending);
  return {
    version: 1,
    replicaId,
    pack: issued.pack,
    jti: issued.jti,
    tenantId: issued.tenant_id,
    aclEpoch: issued.acl_epoch,
    expiresAt: issued.expires_at,
    docs,
    pending,
  };
}

export function queueFieldOps(
  state: LocalOfflineState,
  docId: string,
  next: { title: string; body: string; tags: string[] },
): { state: LocalOfflineState; added: PendingOfflineOp[] } {
  const index = state.docs.findIndex((doc) => doc.id === docId);
  const found = index >= 0 ? state.docs[index] : undefined;
  if (!found) return { state, added: [] };
  const current = cloneDoc(found);
  const normalized = {
    title: next.title.trim(),
    body: next.body,
    tags: normalizeTags(next.tags),
  };
  const added: PendingOfflineOp[] = [];
  const fields: OfflineDocField[] = ["title", "body", "tags"];
  for (const field of fields) {
    const before = current[field];
    const after = normalized[field];
    const same =
      field === "tags"
        ? JSON.stringify(before) === JSON.stringify(after)
        : before === after;
    if (same) continue;
    const base = current.revisions?.[field] ?? null;
    const op: PendingOfflineOp = {
      op_id: newLocalId(),
      doc_id: docId,
      replica_id: state.replicaId,
      kind: "set",
      field,
      value: after,
      base_op_id: base,
    };
    added.push(op);
    if (field === "tags") current.tags = [...(after as string[])];
    else current[field] = String(after);
    current.revisions = { ...(current.revisions ?? {}), [field]: op.op_id };
  }
  if (added.length === 0) return { state, added: [] };
  const docs = [...state.docs];
  docs[index] = current;
  return {
    state: { ...state, docs, pending: [...state.pending, ...added] },
    added,
  };
}

export function mergeSyncResult(
  state: LocalOfflineState,
  result: OfflineSyncResult,
): LocalOfflineState {
  const handled = new Set<string>([
    ...result.accepted,
    ...result.duplicates,
    ...result.conflicts.map((item) => item.op_id),
    ...result.rejected.map((item) => item.op_id),
  ]);
  const pending = state.pending.filter((op) => !handled.has(op.op_id));
  const serverById = new Map(result.docs.map((doc) => [doc.id, cloneDoc(doc)]));
  const docs = state.docs.map((doc) => serverById.get(doc.id) ?? doc);
  for (const [id, doc] of serverById) {
    if (!docs.some((item) => item.id === id)) docs.push(doc);
  }
  return { ...state, docs, pending };
}

export function conflictSummary(conflict: OfflineSyncConflict) {
  return {
    opId: conflict.op_id,
    field: conflict.field ?? "—",
    current: conflict.current_value,
    incoming: conflict.incoming_value,
    reason: conflict.reason ?? "conflict",
  };
}
