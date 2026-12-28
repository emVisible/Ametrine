import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  buildAPI,
  type BuildSession,
  type BuildWorkspace,
} from "../../api/build";
import { useConfirm } from "../../hooks/useConfirm";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import {
  buildCapabilityPayload,
  capabilityFormFrom,
  effectiveCapabilities,
  presetFromForm,
  type CapabilityForm,
} from "../../utils/buildProjects";
import { ErrorNotice } from "../chat";
import { Modal, Tabs } from "../ui";
import { BuildPermissionEditor } from "./BuildPermissionEditor";
import type { MsgKey } from "../../i18n";

export type PermissionScope = "session" | "project";

const PRESET_LABEL_KEY: Record<
  ReturnType<typeof presetFromForm>,
  MsgKey
> = {
  offline: "build.presetOffline",
  standard: "build.presetStandard",
  full: "build.presetFull",
  custom: "build.presetCustom",
};

export function BuildPermissionsModal({
  open,
  onClose,
  workspace,
  session,
  initialScope = "session",
}: {
  open: boolean;
  onClose: () => void;
  workspace: BuildWorkspace;
  session: BuildSession | null;
  initialScope?: PermissionScope;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const canProject = workspace.can_manage !== false;
  const canSession = Boolean(session);
  const [scope, setScope] = useState<PermissionScope>(() =>
    initialScope === "project" && canProject
      ? "project"
      : canSession
        ? "session"
        : "project",
  );
  const hasOverride = Boolean(
    session?.capabilities_override &&
      Object.keys(session.capabilities_override).length > 0,
  );
  const [projectDraft, setProjectDraft] = useState<CapabilityForm>(() =>
    capabilityFormFrom(workspace.capabilities),
  );
  const [sessionDraft, setSessionDraft] = useState<CapabilityForm>(() =>
    capabilityFormFrom(
      effectiveCapabilities(workspace.capabilities, session?.capabilities_override),
    ),
  );
  const draft = scope === "project" ? projectDraft : sessionDraft;
  const setDraft = scope === "project" ? setProjectDraft : setSessionDraft;

  const scopeItems: { key: PermissionScope; label: string }[] = [
    ...(canSession
      ? [{ key: "session" as const, label: t("build.permissionsScopeSession") }]
      : []),
    ...(canProject
      ? [{ key: "project" as const, label: t("build.permissionsScopeProject") }]
      : []),
  ];

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
    queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
    queryClient.invalidateQueries({ queryKey: ["build", "session", session?.id] });
    queryClient.invalidateQueries({ queryKey: ["build", "status"] });
  };

  const save = useMutation({
    mutationFn: async (payload: {
      scope: PermissionScope;
      capabilities: ReturnType<typeof buildCapabilityPayload>;
    }) => {
      if (payload.scope === "project") {
        await buildAPI.patchWorkspace(workspace.id, {
          capabilities: payload.capabilities,
          confirm: true,
        });
        return;
      }
      await buildAPI.patchSessionCapabilities(session!.id, {
        capabilities: payload.capabilities,
        confirm: true,
      });
    },
    onSuccess: (_data, variables) => {
      toast(
        t(
          variables.scope === "project"
            ? "build.permissionsSavedProject"
            : "build.permissionsSavedSession",
        ),
        "success",
      );
      invalidate();
      onClose();
    },
  });

  const reset = useMutation({
    mutationFn: () =>
      buildAPI.patchSessionCapabilities(session!.id, {
        capabilities: {},
        confirm: true,
      }),
    onSuccess: () => {
      toast(t("build.permissionsSavedSession"), "success");
      invalidate();
      onClose();
    },
  });

  const submit = async () => {
    const payload = buildCapabilityPayload(draft);
    const scopeLabel = t(
      scope === "project"
        ? "build.permissionsScopeProject"
        : "build.permissionsScopeSession",
    );
    const summary = `${t(PRESET_LABEL_KEY[presetFromForm(draft)])}${draft.gitEnabled ? " · Git" : ""}`;
    const ok = await confirm({
      title: t("build.capsConfirmTitle"),
      message: t("build.permissionsConfirmMessage", {
        scope: scopeLabel,
        summary,
      }),
      confirmLabel: t("build.capsSave"),
      tone: "accent",
    });
    if (ok) save.mutate({ scope, capabilities: payload });
  };

  const askReset = async () => {
    const ok = await confirm({
      title: t("build.permissionsResetConfirmTitle"),
      message: t("build.permissionsResetConfirmMessage"),
      confirmLabel: t("build.permissionsResetSession"),
      tone: "accent",
    });
    if (ok) reset.mutate();
  };

  const busy = save.isPending || reset.isPending;

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t("build.permissionsTitle")}
      description={t("build.permissionsDesc")}
      width="max-w-xl"
      footer={
        <div className="flex justify-end gap-2">
          <button
            type="button"
            className="a-btn a-btn-outline"
            onClick={onClose}
            disabled={busy}
          >
            {t("build.projectCancel")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-primary"
            disabled={busy}
            onClick={() => void submit()}
          >
            {busy ? t("build.capsSaving") : t("build.permissionsSave")}
          </button>
        </div>
      }
    >
      <div className="space-y-4">
        {scopeItems.length > 1 && (
          <Tabs
            value={scope}
            onChange={(next) => setScope(next as PermissionScope)}
            ariaLabel={t("build.permissionsTitle")}
            className="mb-0"
            items={scopeItems}
          />
        )}
        <p className="text-[11px] leading-relaxed text-ink-subtle">
          {scope === "project"
            ? t("build.permissionsScopeHintProject")
            : t("build.permissionsScopeHintSession")}
        </p>
        {scope === "session" && (
          <div className="flex flex-wrap items-center gap-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken/50 px-3 py-2 text-[11px] text-ink-muted">
            <span className="min-w-0 flex-1">
              {hasOverride
                ? t("build.permissionsSessionOverridden")
                : t("build.permissionsSessionInherited")}
            </span>
            {hasOverride && (
              <button
                type="button"
                className="a-btn a-btn-outline !px-2.5 !py-1 text-[11px]"
                disabled={busy}
                onClick={() => void askReset()}
              >
                {t("build.permissionsResetSession")}
              </button>
            )}
          </div>
        )}
        <BuildPermissionEditor
          value={draft}
          onChange={setDraft}
          disabled={busy}
        />
        {save.isError && (
          <ErrorNotice message={(save.error as Error).message} />
        )}
        {reset.isError && (
          <ErrorNotice message={(reset.error as Error).message} />
        )}
      </div>
    </Modal>
  );
}
