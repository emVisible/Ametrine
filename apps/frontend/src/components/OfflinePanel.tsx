// src/components/OfflinePanel.tsx
// 个人离线授权包、离线文档/冲突、租户密钥层级与加密备份；放在系统设置页。
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { offlineAPI, type OfflinePackStatus } from "../api/offline";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import useAuthStore from "../stores/useAuthStore";
import type { OfflineDoc } from "../api/offline";
import {
  createPackState,
  loadLocalState,
  mergeSyncResult,
  queueFieldOps,
  saveLocalState,
  type LocalOfflineState,
} from "../utils/offlineQueue";
import {
  EmptyState,
  ErrorState,
  Loading,
  Panel,
  Select,
  StatusBadge,
  TextArea,
  TextInput,
} from "./ui";
import { InfoIcon, KeyIcon, WarningIcon } from "./icons";

const PACK_STATUS_KEY: Record<OfflinePackStatus, MsgKey> = {
  active: "offline.packActive",
  stale: "offline.packStale",
  expired: "offline.packExpired",
  revoked: "offline.packRevoked",
};

function packTone(status: OfflinePackStatus) {
  if (status === "active") return "success" as const;
  if (status === "revoked") return "danger" as const;
  return "warning" as const;
}

function formatTime(raw?: string | null) {
  if (!raw) return "—";
  return raw.replace("T", " ").slice(0, 16);
}

function parseTags(raw: string) {
  return raw
    .split(/[,，]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function formatValue(value: unknown) {
  if (typeof value === "string") return value || "（空）";
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function OfflinePanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const userId = useAuthStore((s) => s.user?.id);
  const [local, setLocal] = useState<LocalOfflineState | null>(() =>
    loadLocalState(userId),
  );
  const [editingDocId, setEditingDocId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editBody, setEditBody] = useState("");
  const [editTags, setEditTags] = useState("");
  const [syncError, setSyncError] = useState<string | null>(null);
  const [syncSummary, setSyncSummary] = useState<{
    accepted: number;
    duplicates: number;
    conflicts: number;
    rejected: number;
  } | null>(null);
  const [ttl, setTtl] = useState(86400);
  const [issuedPack, setIssuedPack] = useState<{
    token: string;
    jti: string;
    expires_at: string;
    docs: number;
    epoch: number;
  } | null>(null);
  const [docTitle, setDocTitle] = useState("");
  const [docBody, setDocBody] = useState("");
  const [docTags, setDocTags] = useState("");

  const overview = useQuery({
    queryKey: ["offline", "overview"],
    queryFn: offlineAPI.overview,
    staleTime: 15_000,
  });

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["offline", "overview"] });

  const commitLocal = (
    updater: (prev: LocalOfflineState | null) => LocalOfflineState | null,
  ) => {
    setLocal((prev) => {
      const next = updater(prev);
      saveLocalState(userId, next);
      return next;
    });
  };

  const issue = useMutation({
    mutationFn: () =>
      offlineAPI.createPack({ ttl_seconds: ttl, include_snapshot: true }),
    onSuccess: (data) => {
      setIssuedPack({
        token: data.pack,
        jti: data.jti,
        expires_at: data.expires_at,
        docs: data.snapshot?.docs.length ?? 0,
        epoch: data.acl_epoch,
      });
      if (data.snapshot) {
        commitLocal((prev) => createPackState(data, prev));
        setSyncError(null);
        setSyncSummary(null);
      }
      invalidate();
      toast(
        t("offline.issued", {
          docs: data.snapshot?.docs.length ?? 0,
          epoch: data.acl_epoch,
        }),
        "success",
      );
    },
    onError: (error: Error) =>
      toast(t("offline.issueFailed", { msg: error.message }), "error"),
  });

  const revoke = useMutation({
    mutationFn: (jti: string) => offlineAPI.revokePack(jti),
    onSuccess: () => {
      invalidate();
      toast(t("offline.revoked"), "success");
    },
    onError: (error: Error) =>
      toast(t("offline.revokeFailed", { msg: error.message }), "error"),
  });

  const createDoc = useMutation({
    mutationFn: () =>
      offlineAPI.createDoc({
        title: docTitle.trim(),
        body: docBody,
        tags: parseTags(docTags),
      }),
    onSuccess: () => {
      setDocTitle("");
      setDocBody("");
      setDocTags("");
      invalidate();
      toast(t("offline.docCreated"), "success");
    },
    onError: (error: Error) =>
      toast(t("offline.docFailed", { msg: error.message }), "error"),
  });

  const resolve = useMutation({
    mutationFn: (vars: { opId: string; action: "keep_current" | "apply_offline" }) =>
      offlineAPI.resolveConflict(vars.opId, vars.action),
    onSuccess: () => {
      invalidate();
      toast(t("offline.conflictResolved"), "success");
    },
    onError: (error: Error) =>
      toast(t("offline.conflictFailed", { msg: error.message }), "error"),
  });

  const rotateKey = useMutation({
    mutationFn: offlineAPI.rotateKey,
    onSuccess: (data) => {
      invalidate();
      toast(
        t("offline.rotateDone", { version: data.active_version ?? "—" }),
        "success",
      );
    },
    onError: (error: Error) =>
      toast(t("offline.rotateFailed", { msg: error.message }), "error"),
  });

  const createBackup = useMutation({
    mutationFn: offlineAPI.createBackup,
    onSuccess: (data) => {
      invalidate();
      toast(t("offline.backupCreated", { name: data.name }), "success");
    },
    onError: (error: Error) =>
      toast(t("offline.backupFailed", { msg: error.message }), "error"),
  });

  const download = useMutation({
    mutationFn: async (name: string) => ({
      name,
      blob: await offlineAPI.downloadBackup(name),
    }),
    onSuccess: ({ name, blob }) => {
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      link.click();
      URL.revokeObjectURL(url);
    },
    onError: (error: Error) =>
      toast(t("offline.downloadFailed", { msg: error.message }), "error"),
  });

  const verify = useMutation({
    mutationFn: (name: string) => offlineAPI.verifyBackup(name),
    onSuccess: (data) => {
      toast(
        t("offline.verifyOk", {
          rows: data.ledger_rows,
          docs: data.docs,
        }),
        "success",
      );
    },
    onError: (error: Error) =>
      toast(t("offline.verifyFailed", { msg: error.message }), "error"),
  });

  const syncLocal = useMutation({
    mutationFn: () => {
      if (!local || local.pending.length === 0) {
        return Promise.reject(new Error(t("offline.nothingToSync")));
      }
      return offlineAPI.sync(local.pack, local.pending);
    },
    onSuccess: (result) => {
      commitLocal((prev) =>
        prev ? mergeSyncResult(prev, result) : prev,
      );
      invalidate();
      setSyncError(null);
      setSyncSummary(result.counts);
      setEditingDocId(null);
      toast(
        t("offline.syncDone", {
          accepted: result.counts.accepted,
          conflicts: result.counts.conflicts,
          rejected: result.counts.rejected,
        }),
        result.counts.conflicts > 0 || result.counts.rejected > 0
          ? "warning"
          : "success",
      );
    },
    onError: (error: Error) => setSyncError(error.message),
  });

  const beginEditDoc = (doc: OfflineDoc) => {
    setEditingDocId(doc.id);
    setEditTitle(doc.title);
    setEditBody(doc.body);
    setEditTags(doc.tags.join(", "));
  };

  const queueEdit = () => {
    if (!local || !editingDocId) return;
    const { state: next, added } = queueFieldOps(local, editingDocId, {
      title: editTitle,
      body: editBody,
      tags: parseTags(editTags),
    });
    if (added.length === 0) {
      toast(t("offline.noChanges"), "info");
      return;
    }
    commitLocal(() => next);
    setEditingDocId(null);
    setSyncSummary(null);
    toast(t("offline.queued", { n: added.length }), "success");
  };

  const clearLocal = () => {
    commitLocal(() => null);
    setEditingDocId(null);
    setSyncError(null);
    setSyncSummary(null);
    toast(t("offline.localCleared"), "success");
  };

  const localSection = (
    <Panel
      title={t("offline.localTitle")}
      description={t("offline.localDesc")}
      bodyClass="space-y-3 px-4 py-3"
    >
      {!local ? (
        <p className="text-[12px] leading-relaxed text-ink-subtle">
          {t("offline.localEmpty")}
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge tone={local.pending.length ? "warning" : "success"}>
              {t("offline.localPack", {
                epoch: local.aclEpoch,
                pending: local.pending.length,
                time: formatTime(local.expiresAt),
              })}
            </StatusBadge>
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              disabled={syncLocal.isPending || local.pending.length === 0}
              onClick={() => syncLocal.mutate()}
            >
              {syncLocal.isPending
                ? t("offline.syncing")
                : t("offline.syncNow")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              disabled={syncLocal.isPending}
              onClick={clearLocal}
            >
              {t("offline.clearLocal")}
            </button>
          </div>
          {local.pending.length > 0 && (
            <p className="text-[11px] leading-relaxed text-warning">
              {t("offline.localPendingNote")}
            </p>
          )}
          {syncError && (
            <p
              role="alert"
              className="rounded-[--radius-md] border border-danger-border bg-danger-soft px-2.5 py-2 text-[11px] leading-relaxed text-danger"
            >
              {t("offline.syncRejected", { msg: syncError })}
            </p>
          )}
          {syncSummary && (
            <p className="text-[11px] leading-relaxed text-ink-muted">
              {t("offline.syncSummary", {
                accepted: syncSummary.accepted,
                duplicates: syncSummary.duplicates,
                conflicts: syncSummary.conflicts,
                rejected: syncSummary.rejected,
              })}
            </p>
          )}
          <div>
            <p className="text-[11px] font-medium text-ink-muted">
              {t("offline.localDocsLabel")}
            </p>
            {local.docs.length === 0 ? (
              <p className="mt-1 text-[12px] text-ink-subtle">
                {t("offline.localDocsEmpty")}
              </p>
            ) : (
              <ul className="mt-1 divide-y divide-line-subtle">
                {local.docs.map((doc) => (
                  <li key={doc.id} className="py-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[--text-sm] font-medium text-ink">
                        {doc.title || t("offline.untitled")}
                      </span>
                      {doc.tags.map((tag) => (
                        <StatusBadge key={tag}>{tag}</StatusBadge>
                      ))}
                      <button
                        type="button"
                        className="a-btn a-btn-outline ml-auto !py-0.5 text-[11px]"
                        onClick={() => beginEditDoc(doc)}
                      >
                        {t("offline.editDoc")}
                      </button>
                    </div>
                    {doc.body && (
                      <p className="mt-1 max-h-16 overflow-hidden whitespace-pre-wrap text-[12px] leading-relaxed text-ink-muted">
                        {doc.body}
                      </p>
                    )}
                    {editingDocId === doc.id && (
                      <div className="mt-2 space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
                        <TextInput
                          label={t("offline.docTitleLabel")}
                          value={editTitle}
                          onChange={(e) => setEditTitle(e.target.value)}
                        />
                        <TextInput
                          label={t("offline.docTagsLabel")}
                          value={editTags}
                          onChange={(e) => setEditTags(e.target.value)}
                        />
                        <TextArea
                          label={t("offline.docBodyLabel")}
                          value={editBody}
                          onChange={(e) => setEditBody(e.target.value)}
                          rows={3}
                        />
                        <div className="flex justify-end gap-1.5">
                          <button
                            type="button"
                            className="a-btn a-btn-outline !py-1 text-[11px]"
                            onClick={() => setEditingDocId(null)}
                          >
                            {t("common.cancel")}
                          </button>
                          <button
                            type="button"
                            className="a-btn a-btn-primary !py-1 text-[11px]"
                            onClick={queueEdit}
                          >
                            {t("offline.saveToQueue")}
                          </button>
                        </div>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </Panel>
  );

  if (overview.isLoading && !overview.data && !local) {
    return <Loading label={t("offline.loading")} />;
  }
  if (!overview.data) {
    return (
      <div className="space-y-4">
        {localSection}
        {overview.isError ? (
          <ErrorState
            error={overview.error}
            onRetry={() => overview.refetch()}
            title={t("offline.loadFailed", {
              msg:
                overview.error instanceof Error ? overview.error.message : "",
            })}
          />
        ) : (
          <Loading label={t("offline.loading")} />
        )}
      </div>
    );
  }
  const data = overview.data;
  const key = data.key;

  return (
    <div className="space-y-4">
      {localSection}
      <Panel
        title={t("offline.boundaryTitle")}
        description={t("offline.desc")}
        bodyClass="space-y-2 px-4 py-3"
      >
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-ink-muted">
          <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-subtle" aria-hidden />
          <span>{t("offline.boundaryScope")}</span>
        </p>
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-ink-muted">
          <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-subtle" aria-hidden />
          <span>{t("offline.boundaryRecheck")}</span>
        </p>
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-warning">
          <WarningIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          <span>{t("offline.boundaryRevoke")}</span>
        </p>
      </Panel>

      <Panel
        title={t("offline.packTitle")}
        description={t("offline.packDesc")}
        bodyClass="space-y-3 px-4 py-3"
      >
        <div className="flex flex-wrap items-end gap-2">
          <Select
            label={t("offline.ttl")}
            value={String(ttl)}
            onChange={(value) => setTtl(Number(value))}
            options={[
              { value: "3600", label: t("offline.ttl1h") },
              { value: "86400", label: t("offline.ttl1d") },
              { value: "604800", label: t("offline.ttl7d") },
            ]}
            className="!w-auto !py-1 text-[12px]"
            panelClassName="w-40"
          />
          <button
            type="button"
            className="a-btn a-btn-primary !py-1.5 text-[12px]"
            disabled={issue.isPending}
            onClick={() => issue.mutate()}
          >
            {issue.isPending ? t("offline.issuing") : t("offline.issue")}
          </button>
        </div>
        {issuedPack && (
          <div className="rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
            <p className="text-[11px] font-medium text-ink">
              {t("offline.tokenLabel")}
            </p>
            <TextArea
              readOnly
              rows={3}
              value={issuedPack.token}
              aria-label={t("offline.tokenLabel")}
              className="mt-1 font-mono !text-[10px] break-all"
            />
            <p className="mt-1 text-[11px] text-ink-subtle">
              {t("offline.issuedMeta", {
                docs: issuedPack.docs,
                epoch: issuedPack.epoch,
                time: formatTime(issuedPack.expires_at),
              })}
            </p>
          </div>
        )}
        {data.packs.length === 0 ? (
          <EmptyState
            icon={KeyIcon}
            title={t("offline.packsEmpty")}
            description={t("offline.packsEmptyDesc")}
          />
        ) : (
          <ul className="divide-y divide-line-subtle">
            {data.packs.map((pack) => (
              <li key={pack.jti} className="flex flex-wrap items-center gap-2 py-2">
                <StatusBadge tone={packTone(pack.status)}>
                  {t(PACK_STATUS_KEY[pack.status])}
                </StatusBadge>
                <span className="font-mono text-[11px] text-ink-muted">
                  {pack.jti.slice(0, 8)}
                </span>
                <span className="text-[11px] text-ink-subtle">
                  {t("offline.packMeta", {
                    epoch: pack.acl_epoch,
                    scopes: pack.scopes.join(", "),
                    time: formatTime(pack.expires_at),
                  })}
                </span>
                {pack.status !== "revoked" && (
                  <button
                    type="button"
                    className="a-btn a-btn-outline ml-auto !py-0.5 text-[11px]"
                    disabled={revoke.isPending}
                    onClick={() => revoke.mutate(pack.jti)}
                  >
                    {t("offline.revoke")}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel
        title={t("offline.docsTitle")}
        description={t("offline.docsDesc")}
        bodyClass="space-y-3 px-4 py-3"
      >
        <div className="grid gap-2 sm:grid-cols-2">
          <TextInput
            label={t("offline.docTitleLabel")}
            placeholder={t("offline.docTitlePlaceholder")}
            value={docTitle}
            onChange={(e) => setDocTitle(e.target.value)}
          />
          <TextInput
            label={t("offline.docTagsLabel")}
            placeholder={t("offline.docTagsPlaceholder")}
            value={docTags}
            onChange={(e) => setDocTags(e.target.value)}
          />
        </div>
        <TextArea
          label={t("offline.docBodyLabel")}
          placeholder={t("offline.docBodyPlaceholder")}
          value={docBody}
          onChange={(e) => setDocBody(e.target.value)}
          rows={3}
        />
        <div className="flex justify-end">
          <button
            type="button"
            className="a-btn a-btn-outline !py-1.5 text-[12px]"
            disabled={
              createDoc.isPending || (!docTitle.trim() && !docBody.trim())
            }
            onClick={() => createDoc.mutate()}
          >
            {createDoc.isPending ? t("common.saving") : t("offline.docCreate")}
          </button>
        </div>
        {data.docs.length === 0 ? (
          <p className="text-[12px] text-ink-subtle">{t("offline.docsEmpty")}</p>
        ) : (
          <ul className="divide-y divide-line-subtle">
            {data.docs.map((doc) => (
              <li key={doc.id} className="py-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-[--text-sm] font-medium text-ink">
                    {doc.title || t("offline.untitled")}
                  </span>
                  {doc.tags.map((tag) => (
                    <StatusBadge key={tag}>{tag}</StatusBadge>
                  ))}
                  <span className="ml-auto text-[11px] text-ink-subtle tnum">
                    {t("offline.docMeta", {
                      time: formatTime(doc.updated_at),
                      revs: Object.keys(doc.revisions).length,
                    })}
                  </span>
                </div>
                {doc.body && (
                  <p className="mt-1 max-h-16 overflow-hidden whitespace-pre-wrap text-[12px] leading-relaxed text-ink-muted">
                    {doc.body}
                  </p>
                )}
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel
        title={t("offline.conflictsTitle")}
        description={t("offline.conflictsDesc")}
        bodyClass="px-4 py-3"
      >
        {data.conflicts.length === 0 ? (
          <p className="text-[12px] text-ink-subtle">{t("offline.conflictsEmpty")}</p>
        ) : (
          <ul className="divide-y divide-line-subtle">
            {data.conflicts.map((conflict) => {
              const current = (conflict.conflict as Record<string, unknown>)?.current_value;
              return (
                <li key={conflict.op_id} className="py-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusBadge tone="warning">
                      {conflict.field ?? conflict.reason ?? "conflict"}
                    </StatusBadge>
                    <span className="text-[11px] text-ink-subtle">
                      {t("offline.conflictMeta", {
                        field: conflict.field ?? "—",
                        replica: conflict.replica_id,
                      })}
                    </span>
                    <span className="ml-auto font-mono text-[10px] text-ink-subtle">
                      {conflict.op_id}
                    </span>
                  </div>
                  <div className="mt-1 grid gap-1 text-[11px] sm:grid-cols-2">
                    <div className="rounded-[--radius-md] bg-surface-sunken px-2 py-1">
                      <span className="text-ink-subtle">{t("offline.conflictCurrent")}：</span>
                      <span className="text-ink-muted">{formatValue(current)}</span>
                    </div>
                    <div className="rounded-[--radius-md] bg-surface-sunken px-2 py-1">
                      <span className="text-ink-subtle">{t("offline.conflictIncoming")}：</span>
                      <span className="text-ink-muted">{formatValue(conflict.value)}</span>
                    </div>
                  </div>
                  <div className="mt-1.5 flex justify-end gap-1.5">
                    <button
                      type="button"
                      className="a-btn a-btn-outline !py-0.5 text-[11px]"
                      disabled={resolve.isPending}
                      onClick={() =>
                        resolve.mutate({
                          opId: conflict.op_id,
                          action: "keep_current",
                        })
                      }
                    >
                      {t("offline.keepCurrent")}
                    </button>
                    <button
                      type="button"
                      className="a-btn a-btn-primary !py-0.5 text-[11px]"
                      disabled={resolve.isPending}
                      onClick={() =>
                        resolve.mutate({
                          opId: conflict.op_id,
                          action: "apply_offline",
                        })
                      }
                    >
                      {t("offline.applyOffline")}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </Panel>

      <Panel
        title={t("offline.keysTitle")}
        description={t("offline.keysDesc")}
        bodyClass="space-y-3 px-4 py-3"
      >
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge tone={key.initialized ? "success" : "neutral"}>
            {key.initialized
              ? t("offline.keyVersion", { version: key.active_version ?? "—" })
              : t("offline.keyUninitialized")}
          </StatusBadge>
          <span className="text-[11px] text-ink-subtle">
            {t("offline.keySpaces", { spaces: key.spaces.join(", ") })}
          </span>
          <button
            type="button"
            className="a-btn a-btn-outline ml-auto !py-1 text-[11px]"
            disabled={rotateKey.isPending}
            onClick={() => rotateKey.mutate()}
          >
            {rotateKey.isPending ? t("common.saving") : t("offline.rotateKey")}
          </button>
        </div>
        <p className="text-[11px] leading-relaxed text-ink-subtle">{key.note}</p>
      </Panel>

      <Panel
        title={t("offline.backupTitle")}
        description={t("offline.backupDesc")}
        bodyClass="space-y-3 px-4 py-3"
      >
        <div className="flex justify-end">
          <button
            type="button"
            className="a-btn a-btn-primary !py-1.5 text-[12px]"
            disabled={createBackup.isPending}
            onClick={() => createBackup.mutate()}
          >
            {createBackup.isPending
              ? t("common.saving")
              : t("offline.backupCreate")}
          </button>
        </div>
        {data.backups.length === 0 ? (
          <p className="text-[12px] text-ink-subtle">{t("offline.backupsEmpty")}</p>
        ) : (
          <ul className="divide-y divide-line-subtle">
            {data.backups.map((backup) => (
              <li
                key={backup.name}
                className="flex flex-wrap items-center gap-2 py-2"
              >
                <span className="font-mono text-[11px] text-ink-muted">
                  {backup.name}
                </span>
                <span className="text-[11px] text-ink-subtle tnum">
                  {t("offline.backupMeta", {
                    version: backup.key_version,
                    size: Math.max(1, Math.round(backup.bytes / 1024)),
                    time: formatTime(backup.created_at),
                  })}
                </span>
                <span className="ml-auto flex gap-1.5">
                  <button
                    type="button"
                    className="a-btn a-btn-outline !py-0.5 text-[11px]"
                    disabled={verify.isPending}
                    onClick={() => verify.mutate(backup.name)}
                  >
                    {t("offline.verify")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-outline !py-0.5 text-[11px]"
                    disabled={download.isPending}
                    onClick={() => download.mutate(backup.name)}
                  >
                    {t("offline.download")}
                  </button>
                </span>
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </div>
  );
}
