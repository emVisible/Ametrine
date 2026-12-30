import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { buildAPI, type BuildWorkspace } from "../../api/build";
import { useConfirm } from "../../hooks/useConfirm";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import {
  buildCapabilityPayload,
  capabilityFormFrom,
  presetFromForm,
  type CapabilityForm,
} from "../../utils/buildProjects";
import { AclButton } from "../AclDialog";
import { BuildPermissionEditor } from "../build/BuildPermissionEditor";
import { ErrorNotice } from "../chat";
import { Modal } from "../ui";

const PERMISSION_PRESET_LABEL_KEY: Record<ReturnType<typeof presetFromForm>, MsgKey> = {
  "read-only": "build.permReadOnly",
  "workspace-write": "build.permWorkspaceWrite",
  "danger-full-access": "build.permFullAccess",
};

/**
 * 共享 workspace 设置对话框：Build 与 PA 从同一个入口打开，承载重命名、
 * 权限预设、生命周期（归档/恢复/删除）与访问控制。只做管理，不导航到任何会话。
 */
export function WorkspaceSettingsDialog({
  workspace,
  onClose,
  onArchived,
  onDeleted,
}: {
  workspace: BuildWorkspace | null;
  onClose: () => void;
  onArchived?: (workspace: BuildWorkspace) => void;
  onDeleted?: (workspace: BuildWorkspace) => void;
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const [current, setCurrent] = useState<BuildWorkspace | null>(workspace);
  const [editName, setEditName] = useState(workspace?.name ?? "");
  const [deleteFiles, setDeleteFiles] = useState(false);
  const [capForm, setCapForm] = useState<CapabilityForm>(() =>
    capabilityFormFrom(workspace?.capabilities),
  );

  // 调用方以 key={workspace.id} 挂载；切换管理对象时重置本地表单。
  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
    queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
    queryClient.invalidateQueries({ queryKey: ["build", "status"] });
  };

  const renameProject = useMutation({
    mutationFn: ({ id, name }: { id: string; name: string }) =>
      buildAPI.patchWorkspace(id, { name: name.trim() }),
    onSuccess: (updated) => {
      queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      setCurrent(updated);
      setEditName(updated.name);
    },
  });

  const saveProjectCaps = useMutation({
    mutationFn: ({
      id,
      capabilities,
    }: {
      id: string;
      capabilities: ReturnType<typeof buildCapabilityPayload>;
    }) => buildAPI.patchWorkspace(id, { capabilities, confirm: true }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "session"] });
      invalidate();
      onClose();
    },
  });

  const setProjectArchived = useMutation({
    mutationFn: ({ id, archived }: { id: string; archived: boolean }) =>
      buildAPI.patchWorkspace(id, { archived, confirm: true }),
    onSuccess: (updated) => {
      invalidate();
      setCurrent(updated);
      onArchived?.(updated);
    },
  });

  const deleteProject = useMutation({
    mutationFn: ({
      id,
      deleteFiles: removeFiles,
    }: {
      id: string;
      deleteFiles: boolean;
      target: BuildWorkspace;
    }) => buildAPI.deleteWorkspace(id, removeFiles),
    onSuccess: (_result, variables) => {
      invalidate();
      onClose();
      onDeleted?.(variables.target);
    },
  });

  const submitProjectArchive = async () => {
    if (!current) return;
    const nextArchived = !current.archived;
    const ok = await confirm({
      title: t(
        nextArchived ? "build.projectArchiveTitle" : "build.projectRestoreTitle",
        { name: current.name },
      ),
      message: t(
        nextArchived ? "build.projectArchiveHint" : "build.projectRestoreHint",
      ),
      confirmLabel: t(nextArchived ? "build.projectArchive" : "build.projectRestore"),
      tone: nextArchived ? "danger" : "accent",
    });
    if (ok) {
      setProjectArchived.mutate({ id: current.id, archived: nextArchived });
    }
  };

  const submitProjectDelete = async () => {
    if (!current) return;
    const target = current;
    const ok = await confirm({
      title: t("build.projectDeleteTitle", { name: target.name }),
      message: t("build.projectDeleteMessage"),
      confirmLabel: t("build.projectDelete"),
      tone: "danger",
    });
    if (ok) {
      deleteProject.mutate({
        id: target.id,
        deleteFiles,
        target,
      });
    }
  };

  const submitProjectCaps = async () => {
    if (!current) return;
    const payload = buildCapabilityPayload(capForm);
    const ok = await confirm({
      title: t("build.capsConfirmTitle"),
      message: t("build.capsConfirmMessage", {
        summary: t(PERMISSION_PRESET_LABEL_KEY[presetFromForm(capForm)]),
      }),
      confirmLabel: t("build.capsSave"),
      tone: "accent",
    });
    if (ok) {
      saveProjectCaps.mutate({ id: current.id, capabilities: payload });
    }
  };

  return (
    <Modal
      open={current !== null}
      onClose={onClose}
      title={t("build.capsProjectSettings")}
      description={current ? `${current.name} · ${current.root_path}` : ""}
      width="max-w-lg"
      footer={
        <div className="flex justify-end gap-2">
          <button type="button" className="a-btn a-btn-outline" onClick={onClose}>
            {t("build.projectCancel")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-primary"
            disabled={saveProjectCaps.isPending || Boolean(current?.archived)}
            onClick={() => void submitProjectCaps()}
          >
            {saveProjectCaps.isPending ? t("build.capsSaving") : t("build.capsSave")}
          </button>
        </div>
      }
    >
      {current && (
        <div className="flex flex-col gap-3">
          <div className="rounded-[--radius-md] border border-line-subtle p-3">
            <p className="text-[--text-sm] font-medium text-ink">
              {t("build.projectLifecycleTitle")}
            </p>
            <p className="mt-0.5 text-[11px] leading-relaxed text-ink-subtle">
              {current.archived
                ? t("build.projectRestoreHint")
                : t("build.projectArchiveHint")}
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                disabled={setProjectArchived.isPending}
                onClick={() => void submitProjectArchive()}
              >
                {setProjectArchived.isPending
                  ? t("build.capsSaving")
                  : current.archived
                    ? t("build.projectRestore")
                    : t("build.projectArchive")}
              </button>
              {current.can_delete !== false && (
                <>
                  <label className="flex items-center gap-1.5 text-[11px] text-ink-muted">
                    <input
                      type="checkbox"
                      checked={deleteFiles}
                      onChange={(event) => setDeleteFiles(event.target.checked)}
                    />
                    {t("build.projectDeleteFiles")}
                  </label>
                  <button
                    type="button"
                    className="a-btn a-btn-ghost !py-1 text-[11px] text-danger"
                    disabled={deleteProject.isPending}
                    onClick={() => void submitProjectDelete()}
                  >
                    {deleteProject.isPending
                      ? t("build.capsSaving")
                      : t("build.projectDelete")}
                  </button>
                </>
              )}
            </div>
            {setProjectArchived.isError && (
              <ErrorNotice message={(setProjectArchived.error as Error).message} />
            )}
            {deleteProject.isError && (
              <ErrorNotice message={(deleteProject.error as Error).message} />
            )}
          </div>
          {current.tenant_id != null && current.can_manage !== false && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-[--radius-md] border border-line-subtle p-3">
              <div className="min-w-0">
                <p className="text-[--text-sm] font-medium text-ink">
                  {t("build.projectAccessTitle")}
                </p>
                <p className="mt-0.5 text-[11px] leading-relaxed text-ink-subtle">
                  {t("build.projectAccessHint")}
                </p>
              </div>
              <AclButton
                resourceType="workspace"
                resourceId={current.id}
                title={current.name}
                className="a-btn a-btn-outline !py-1 text-[11px]"
              />
            </div>
          )}
          <div className="flex items-end gap-2">
            <label className="block flex-1 text-[11px] text-ink-subtle">
              {t("build.projectName")}
              <input
                className="a-input mt-1"
                aria-label={t("build.projectName")}
                value={editName}
                maxLength={120}
                onChange={(event) => setEditName(event.target.value)}
              />
            </label>
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              disabled={
                renameProject.isPending ||
                !editName.trim() ||
                editName.trim() === current.name
              }
              onClick={() => {
                renameProject.mutate({
                  id: current.id,
                  name: editName,
                });
              }}
            >
              {renameProject.isPending ? t("build.capsSaving") : t("build.projectRename")}
            </button>
          </div>
          {renameProject.isError && (
            <ErrorNotice message={(renameProject.error as Error).message} />
          )}
          <BuildPermissionEditor value={capForm} onChange={setCapForm} />
          <p className="text-[11px] text-ink-subtle">{t("build.capsDesc")}</p>
          {saveProjectCaps.isError && (
            <ErrorNotice message={(saveProjectCaps.error as Error).message} />
          )}
        </div>
      )}
    </Modal>
  );
}
