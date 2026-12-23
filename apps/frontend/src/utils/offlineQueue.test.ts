// src/utils/offlineQueue.test.ts
import { describe, expect, it } from "vitest";
import type { OfflineDoc, OfflinePackIssued, OfflineSyncResult } from "../api/offline";
import {
  createPackState,
  loadLocalState,
  mergeSyncResult,
  queueFieldOps,
  saveLocalState,
} from "./offlineQueue";

function doc(overrides: Partial<OfflineDoc> = {}): OfflineDoc {
  return {
    id: "doc-1",
    tenant_id: 1,
    owner_user_id: 1,
    title: "标题",
    body: "正文",
    tags: ["a"],
    revisions: { title: "create-op", body: "create-op", tags: "create-op" },
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

function issued(docs: OfflineDoc[]): OfflinePackIssued {
  return {
    pack: "offp_token",
    jti: "jti-1",
    tenant_id: 1,
    device_id: null,
    scopes: ["offline:read", "offline:write"],
    acl_epoch: 2,
    issued_at: "2026-12-23T00:00:00Z",
    expires_at: "2026-12-24T00:00:00Z",
    ttl_seconds: 86400,
    snapshot: { tenant_id: 1, acl_epoch: 2, docs },
  };
}

function syncResult(overrides: Partial<OfflineSyncResult> = {}): OfflineSyncResult {
  return {
    ok: true,
    pack: { jti: "jti-1", tenant_id: 1, acl_epoch: 2, expires_at: "2026-12-24T00:00:00Z" },
    counts: { accepted: 0, duplicates: 0, conflicts: 0, rejected: 0 },
    accepted: [],
    duplicates: [],
    conflicts: [],
    rejected: [],
    docs: [],
    ...overrides,
  };
}

describe("offlineQueue", () => {
  it("签发快照后把字段改动转成基线感知的 op-log", () => {
    const state = createPackState(issued([doc()]), null);
    expect(state.docs[0]?.title).toBe("标题");
    expect(state.pending).toEqual([]);
    expect(state.replicaId).toBeTruthy();

    const first = queueFieldOps(state, "doc-1", {
      title: "  新标题  ",
      body: "正文",
      tags: ["a"],
    });
    expect(first.added).toHaveLength(1);
    expect(first.added[0]).toMatchObject({
      doc_id: "doc-1",
      field: "title",
      value: "新标题",
      base_op_id: "create-op",
      kind: "set",
      replica_id: state.replicaId,
    });
    expect(first.state.docs[0]?.title).toBe("新标题");
    expect(first.state.docs[0]?.revisions.title).toBe(first.added[0]?.op_id);

    const second = queueFieldOps(first.state, "doc-1", {
      title: "新标题",
      body: "离线正文",
      tags: ["x", " y ", "x"],
    });
    expect(second.added.map((op) => op.field)).toEqual(["body", "tags"]);
    expect(second.added[0]?.base_op_id).toBe("create-op");
    expect(second.added[1]?.value).toEqual(["x", "y"]);
    expect(second.state.pending).toHaveLength(3);

    const noop = queueFieldOps(second.state, "doc-1", {
      title: "新标题",
      body: "离线正文",
      tags: ["x", "y"],
    });
    expect(noop.added).toEqual([]);
    expect(noop.state).toBe(second.state);
  });

  it("同步结果只移除已处理 op，冲突 op 被移出队列并采用服务端文档", () => {
    const state = createPackState(issued([doc()]), null);
    const edited = queueFieldOps(state, "doc-1", {
      title: "离线标题",
      body: "离线正文",
      tags: ["a"],
    });
    const [titleOp, bodyOp] = edited.added;
    if (!titleOp || !bodyOp) throw new Error("expected two ops");
    const merged = mergeSyncResult(edited.state, syncResult({
      counts: { accepted: 1, duplicates: 0, conflicts: 1, rejected: 0 },
      accepted: [titleOp.op_id],
      conflicts: [
        {
          op_id: bodyOp.op_id,
          doc_id: "doc-1",
          field: "body",
          current_value: "并发正文",
          incoming_value: "离线正文",
          reason: "base_mismatch",
        },
      ],
      docs: [doc({ title: "离线标题", body: "并发正文" })],
    }));
    expect(merged.pending).toEqual([]);
    expect(merged.docs[0]?.title).toBe("离线标题");
    expect(merged.docs[0]?.body).toBe("并发正文");
  });

  it("重新签发快照时按当前版本重放仍匹配的待同步操作", () => {
    const state = createPackState(issued([doc()]), null);
    const edited = queueFieldOps(state, "doc-1", {
      title: "重放标题",
      body: "正文",
      tags: ["a"],
    });
    const next = createPackState(
      issued([doc({ revisions: { title: "create-op", body: "other-op", tags: "create-op" } })]),
      edited.state,
    );
    expect(next.docs[0]?.title).toBe("重放标题");
    expect(next.docs[0]?.revisions.title).toBe(edited.added[0]?.op_id);
    expect(next.pending).toHaveLength(1);
  });

  it("localStorage 读写与损坏数据降级", () => {
    const data = new Map<string, string>();
    const storage = {
      getItem: (key: string) => data.get(key) ?? null,
      setItem: (key: string, value: string) => void data.set(key, value),
      removeItem: (key: string) => void data.delete(key),
    } as Storage;
    const state = createPackState(issued([doc()]), null);
    saveLocalState(7, state, storage);
    expect(loadLocalState(7, storage)).toEqual(state);
    saveLocalState(7, null, storage);
    expect(loadLocalState(7, storage)).toBeNull();
    data.set("ametrine.offline.v1.7", "{bad json");
    expect(loadLocalState(7, storage)).toBeNull();
  });
});
