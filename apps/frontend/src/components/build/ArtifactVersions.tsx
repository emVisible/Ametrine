import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  buildAPI,
  type BuildArtifact,
  type BuildArtifactVersion,
} from "../../api/build";
import { useConfirm } from "../../hooks/useConfirm";
import { useI18n } from "../../i18n/context";
import { artifactVersionReasonKey, formatBytes } from "../../utils/buildFiles";

/** 单个产物的历史快照列表：查看 + 恢复到指定版本（确认后先存当前快照）。 */
export function ArtifactVersions({
  sessionId,
  artifact,
  onChanged,
}: {
  sessionId: string;
  artifact: BuildArtifact;
  onChanged: () => void;
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const versionsKey = ["build", "artifact-versions", sessionId, artifact.id] as const;
  const versions = useQuery({
    queryKey: versionsKey,
    queryFn: () => buildAPI.artifactVersions(sessionId, artifact.id),
    staleTime: 3000,
  });
  const restore = useMutation({
    mutationFn: (versionId: string) =>
      buildAPI.restoreArtifact(sessionId, artifact.id, versionId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: versionsKey });
      onChanged();
    },
  });

  const askRestore = async (version: BuildArtifactVersion) => {
    const ok = await confirm({
      title: t("build.versionRestoreTitle"),
      message: t("build.versionRestoreMessage"),
      confirmLabel: t("build.versionRestore"),
      cancelLabel: t("common.cancel"),
      tone: "accent",
    });
    if (ok) restore.mutate(version.id);
  };

  const rows = versions.data?.versions ?? [];
  return (
    <div
      className="mt-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken/60 px-2.5 py-2"
      data-testid="artifact-versions"
    >
      <h4 className="text-[11px] font-medium text-ink">
        {t("build.versionsTitle")}
      </h4>
      {versions.isLoading ? (
        <p className="mt-1 text-[10px] text-ink-subtle">{t("common.loading")}</p>
      ) : versions.isError ? (
        <p className="mt-1 text-[10px] text-danger" role="alert">
          {t("build.versionsFailed", {
            msg: (versions.error as Error).message,
          })}
        </p>
      ) : rows.length === 0 ? (
        <p className="mt-1 text-[10px] text-ink-subtle">
          {t("build.versionsEmpty")}
        </p>
      ) : (
        <ul className="mt-1 divide-y divide-line-subtle">
          {rows.map((version) => (
            <li
              key={version.id}
              className="flex flex-wrap items-center gap-2 py-1.5 text-[10px] text-ink-subtle"
            >
              <span className="min-w-0 flex-1">
                <span className="text-ink-muted">
                  {t(artifactVersionReasonKey(version.reason))}
                </span>{" "}
                · {formatBytes(version.size)} ·{" "}
                <span className="font-mono">{version.sha256.slice(0, 8)}</span>
                {version.created_at
                  ? ` · ${new Date(version.created_at).toLocaleString()}`
                  : ""}
              </span>
              <button
                type="button"
                className="a-btn a-btn-outline !py-0.5 text-[10px]"
                disabled={restore.isPending}
                onClick={() => void askRestore(version)}
              >
                {t("build.versionRestore")}
              </button>
            </li>
          ))}
        </ul>
      )}
      {restore.isError && (
        <p className="mt-1 text-[10px] text-danger" role="alert">
          {t("build.versionRestoreFailed", {
            msg: (restore.error as Error).message,
          })}
        </p>
      )}
    </div>
  );
}

/** 产物回收站：恢复最新快照或彻底删除（危险确认）。 */
export function ArtifactTrash({
  sessionId,
  trash,
  onChanged,
}: {
  sessionId: string;
  trash: BuildArtifact[];
  onChanged: () => void;
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const invalidate = () => {
    void queryClient.invalidateQueries({
      queryKey: ["build", "session", sessionId],
    });
    onChanged();
  };
  const restore = useMutation({
    mutationFn: (artifactId: string) =>
      buildAPI.restoreArtifact(sessionId, artifactId, null),
    onSuccess: invalidate,
  });
  const purge = useMutation({
    mutationFn: (artifactId: string) =>
      buildAPI.purgeArtifact(sessionId, artifactId),
    onSuccess: invalidate,
  });

  if (trash.length === 0) return null;

  const askPurge = async (artifact: BuildArtifact) => {
    const ok = await confirm({
      title: t("build.trashPurgeTitle", { path: artifact.path }),
      message: t("build.trashPurgeMessage"),
      confirmLabel: t("build.trashPurge"),
      cancelLabel: t("common.cancel"),
      tone: "danger",
    });
    if (ok) purge.mutate(artifact.id);
  };

  return (
    <div data-testid="artifact-trash">
      <h3 className="a-section-title mb-1.5">{t("build.trashTitle")}</h3>
      <p className="mb-1.5 text-[10px] text-ink-subtle">{t("build.trashDesc")}</p>
      <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
        {trash.map((artifact) => (
          <li key={artifact.id} className="flex flex-wrap items-center gap-2 px-3 py-2">
            <div className="min-w-0 flex-1">
              <div className="truncate text-[11px] font-medium text-ink">
                {artifact.path}
              </div>
              <div className="mt-0.5 text-[10px] text-ink-subtle">
                {artifact.kind} · {formatBytes(artifact.size)}
                {artifact.deleted_at
                  ? ` · ${new Date(artifact.deleted_at).toLocaleString()}`
                  : ""}
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                className="a-btn a-btn-outline !py-0.5 text-[10px]"
                disabled={restore.isPending || purge.isPending}
                onClick={() => restore.mutate(artifact.id)}
              >
                {t("build.trashRestore")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-outline !py-0.5 text-[10px] text-danger"
                disabled={restore.isPending || purge.isPending}
                onClick={() => void askPurge(artifact)}
              >
                {t("build.trashPurge")}
              </button>
            </div>
          </li>
        ))}
      </ul>
      {restore.isError && (
        <p className="mt-1.5 text-[10px] text-danger" role="alert">
          {t("build.trashRestoreFailed", {
            msg: (restore.error as Error).message,
          })}
        </p>
      )}
      {purge.isError && (
        <p className="mt-1.5 text-[10px] text-danger" role="alert">
          {t("build.trashPurgeFailed", {
            msg: (purge.error as Error).message,
          })}
        </p>
      )}
    </div>
  );
}
