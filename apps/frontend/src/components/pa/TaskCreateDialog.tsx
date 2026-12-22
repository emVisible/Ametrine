// 概览 → 工作台「新建任务」弹层：不经过 Amy 对话意图分类，直接生成 TaskSpec 并派发。
import { useState } from "react";
import { ErrorNotice } from "../chat";
import {
  Modal,
  Select,
  TextArea,
  TextInput,
} from "../ui";
import { useI18n } from "../../i18n/context";
import {
  PA_DELIVERY_PRESETS,
  buildTaskCreateSpec,
  paDeliveryPreset,
  paDeliveryPresetLabel,
  type TaskCreateDraft,
} from "../../utils/pa";

export interface TaskCreateProject {
  id: string;
  name: string;
  updated_at?: string;
}

function TaskCreateForm({
  projects,
  projectsLoading,
  projectsError,
  busy,
  createError,
  onClose,
  onSubmit,
}: {
  projects: TaskCreateProject[];
  projectsLoading?: boolean;
  projectsError?: string | null;
  busy?: boolean;
  createError?: string | null;
  onClose: () => void;
  onSubmit: (spec: NonNullable<ReturnType<typeof buildTaskCreateSpec>>) => void;
}) {
  const { t } = useI18n();
  const [goal, setGoal] = useState("");
  const [title, setTitle] = useState("");
  const [acceptanceText, setAcceptanceText] = useState(() =>
    t("workbench.acceptanceDefault"),
  );
  const [projectId, setProjectId] = useState("");
  const [preset, setPreset] = useState("standard");
  const [approvalPolicy, setApprovalPolicy] = useState<"standard" | "strict">(
    "standard",
  );

  // 与后端默认工作区顺序一致：最近更新优先（旧项目缺 updated_at 时排后面）。
  const sortedProjects = [...projects].sort((a, b) =>
    (b.updated_at ?? "").localeCompare(a.updated_at ?? ""),
  );
  const activeProjectId = projectId || sortedProjects[0]?.id || "";
  const selectedProject = sortedProjects.find(
    (item) => item.id === activeProjectId,
  );
  const currentPreset = paDeliveryPreset(preset);
  const summary = t("workbench.summary", {
    project: selectedProject?.name || t("workbench.projectDefault"),
    preset: paDeliveryPresetLabel(preset, t),
    policy: t(
      approvalPolicy === "strict"
        ? "workbench.approvalStrict"
        : "workbench.approvalStandard",
    ),
  });

  const submit = () => {
    const draft: TaskCreateDraft = {
      goal,
      title,
      acceptanceText,
      projectId: activeProjectId,
      preset,
      approvalPolicy,
    };
    const spec = buildTaskCreateSpec(draft);
    if (spec) onSubmit(spec);
  };

  return (
    <div className="space-y-3.5">
      <div>
        <TextArea
          label={t("workbench.goalLabel")}
          value={goal}
          onChange={(event) => setGoal(event.target.value)}
          placeholder={t("workbench.goalPlaceholder")}
          rows={4}
          disabled={busy}
          autoFocus
        />
        {!goal.trim() && (
          <p className="mt-1 text-[11px] text-ink-subtle">
            {t("workbench.goalRequired")}
          </p>
        )}
      </div>

      <div className="grid gap-3.5 sm:grid-cols-2">
        <TextInput
          label={t("workbench.titleLabel")}
          optional={t("workbench.titleOptional")}
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          placeholder={t("workbench.titlePlaceholder")}
          disabled={busy}
        />

        {projectsLoading ? (
          <p className="self-end pb-2 text-[11px] text-ink-subtle">
            {t("workbench.projectLoading")}
          </p>
        ) : sortedProjects.length ? (
          <Select
            label={t("workbench.projectLabel")}
            value={activeProjectId}
            onChange={(value) => setProjectId(String(value))}
            options={sortedProjects.map((item) => ({
              value: item.id,
              label: item.name,
            }))}
            disabled={busy}
          />
        ) : (
          <div className="self-end pb-1.5">
            <p className="text-[11px] text-ink-subtle">
              {t("workbench.noProjects")}
            </p>
          </div>
        )}
      </div>

      {projectsError && (
        <p role="alert" className="text-[11px] text-danger">
          {t("workbench.projectFailed", { msg: projectsError })}
        </p>
      )}

      <div className="grid gap-3.5 sm:grid-cols-2">
        <Select
          label={t("workbench.presetLabel")}
          value={preset}
          onChange={(value) => setPreset(String(value))}
          options={PA_DELIVERY_PRESETS.map((item) => ({
            value: item.id,
            label: t(item.labelKey),
          }))}
          hint={t(currentPreset.hintKey)}
          disabled={busy}
        />
        <Select
          label={t("workbench.approvalLabel")}
          value={approvalPolicy}
          onChange={(value) =>
            setApprovalPolicy(value === "strict" ? "strict" : "standard")
          }
          options={[
            { value: "standard", label: t("workbench.approvalStandard") },
            { value: "strict", label: t("workbench.approvalStrict") },
          ]}
          disabled={busy}
        />
      </div>

      <TextArea
        label={t("workbench.acceptanceLabel")}
        hint={t("workbench.acceptanceHint")}
        value={acceptanceText}
        onChange={(event) => setAcceptanceText(event.target.value)}
        rows={2}
        disabled={busy}
      />

      <p className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2 text-[11px] text-ink-muted">
        {summary}
      </p>

      {createError && (
        <ErrorNotice message={t("workbench.failed", { msg: createError })} />
      )}

      <div className="flex justify-end gap-2 pt-1">
        <button
          type="button"
          className="a-btn a-btn-ghost"
          disabled={busy}
          onClick={onClose}
        >
          {t("common.cancel")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-primary"
          disabled={busy || !goal.trim()}
          onClick={submit}
        >
          {busy ? t("workbench.submitting") : t("workbench.submit")}
        </button>
      </div>
    </div>
  );
}

export function TaskCreateDialog({
  open,
  projects,
  projectsLoading = false,
  projectsError = null,
  busy = false,
  createError = null,
  onClose,
  onSubmit,
}: {
  open: boolean;
  projects: TaskCreateProject[];
  projectsLoading?: boolean;
  projectsError?: string | null;
  busy?: boolean;
  createError?: string | null;
  onClose: () => void;
  onSubmit: (spec: NonNullable<ReturnType<typeof buildTaskCreateSpec>>) => void;
}) {
  const { t } = useI18n();
  return (
    <Modal
      open={open}
      onClose={() => {
        if (!busy) onClose();
      }}
      title={t("workbench.createTitle")}
      description={t("workbench.createDesc")}
      width="max-w-xl"
    >
      {/* 表单只在打开时挂载：关闭/重开自动清空草稿与 requestId 状态。 */}
      {open ? (
        <TaskCreateForm
          projects={projects}
          projectsLoading={projectsLoading}
          projectsError={projectsError}
          busy={busy}
          createError={createError}
          onClose={onClose}
          onSubmit={onSubmit}
        />
      ) : null}
    </Modal>
  );
}
