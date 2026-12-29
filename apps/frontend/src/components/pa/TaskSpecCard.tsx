import { useState } from "react";
import type { PaTaskSpec } from "../../api/pa";
import type { BuildCapabilities, BuildContextRef, BuildWorkspace } from "../../api/build";
import { useI18n } from "../../i18n/context";
import { LayersIcon } from "../icons";
import { Modal } from "../ui";
import { LocalRefsPicker } from "../build/LocalRefsPicker";
import { ContextRefPicker } from "../build/ContextRefPicker";
import {
  contextRefKey,
  contextRefLabel,
  mergeContextRef,
  pruneRootContextRefs,
  removeContextRef,
} from "../../utils/buildContext";
import {
  confirmedTaskSpec,
  PA_DELIVERY_PRESETS,
  PA_DISPATCH_MODES,
  paDeliveryPreset,
  type PaDispatchMode,
} from "../../utils/pa";

type TaskSpecProject = Pick<BuildWorkspace, "id" | "name" | "root_path"> & {
  capabilities?: BuildCapabilities;
};

export function TaskSpecCard({
  spec,
  projects = [],
  busy = false,
  onConfirm,
  onCancel,
}: {
  spec: PaTaskSpec;
  projects?: TaskSpecProject[];
  busy?: boolean;
  onConfirm: (spec: PaTaskSpec) => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const initialProject = String(spec.project_ref?.project_id ?? "");
  const [projectId, setProjectId] = useState(initialProject);
  const [preset, setPreset] = useState(
    () => spec.deliverable_preset || "standard",
  );
  const [taskProfile, setTaskProfile] = useState<"standard" | "deep_research">(
    () => spec.task_profile === "deep_research" ? "deep_research" : "standard",
  );
  const [dispatchMode, setDispatchMode] = useState<PaDispatchMode>(
    () => spec.dispatch_mode || "auto",
  );
  const currentDispatch = PA_DISPATCH_MODES.find((item) => item.id === dispatchMode) ?? PA_DISPATCH_MODES[0]!;
  const presetHintKey = paDeliveryPreset(preset).hintKey;
  const selectedProject = projects.find((item) => item.id === projectId);
  const [contextRefs, setContextRefs] = useState<BuildContextRef[]>(
    () => spec.context_refs ?? [],
  );
  const [localRefsOpen, setLocalRefsOpen] = useState(false);
  const memoryRefs = contextRefs.filter(
    (ref) => ref.type === "personal_quote" || ref.type === "memory_item",
  );
  const otherRefs = contextRefs.filter(
    (ref) => ref.type !== "personal_quote" && ref.type !== "memory_item",
  );

  const addLocalRef = (ref: BuildContextRef) => {
    setContextRefs((current) => mergeContextRef(current, ref));
  };
  const removeContextRefAt = (index: number) => {
    setContextRefs((current) => current.filter((_, i) => i !== index));
  };
  const removeMemoryRef = (ref: BuildContextRef) => {
    setContextRefs((current) => removeContextRef(current, ref));
  };
  const removeRootContextRefs = (rootId: string) => {
    setContextRefs((current) => pruneRootContextRefs(current, rootId));
  };

  const confirm = () => {
    onConfirm(
      confirmedTaskSpec(
        { ...spec, task_profile: taskProfile },
        contextRefs,
        projectId,
        preset,
        undefined,
        { mode: dispatchMode, sessionId: spec.session_id ?? null },
      ),
    );
  };

  return (
    <section
      className="overflow-hidden rounded-[--radius-xl] border border-accent-border/70 bg-surface shadow-card"
      data-testid="task-spec-card"
    >
      <header className="flex flex-wrap items-center gap-2 border-b border-line-subtle bg-accent-soft/35 px-4 py-3">
        <span
          aria-hidden
          className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-accent-soft text-accent-ink"
        >
          <LayersIcon className="h-3.5 w-3.5" />
        </span>
        <h3 className="text-[13px] font-semibold text-ink">{t("amy.taskSpecTitle")}</h3>
        <span className="rounded-full border border-line-subtle bg-surface px-2 py-0.5 text-[10px] font-medium text-ink-subtle">
          Full
        </span>
      </header>

      <div className="px-4 py-3.5">
        <p className="text-[11px] leading-relaxed text-ink-subtle">{t("amy.taskSpecHint")}</p>

        <dl className="mt-3.5 space-y-3">
          <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
            <dt className="pt-0.5 text-[11px] text-ink-subtle">{t("amy.titleLabel")}</dt>
            <dd className="text-[13px] font-medium leading-relaxed text-ink">{spec.title}</dd>
          </div>
          <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
            <dt className="pt-0.5 text-[11px] text-ink-subtle">{t("amy.goalLabel")}</dt>
            <dd className="whitespace-pre-wrap text-[12px] leading-relaxed text-ink">
              {spec.goal}
            </dd>
          </div>
          {spec.acceptance.length > 0 && (
            <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
              <dt className="pt-0.5 text-[11px] text-ink-subtle">
                {t("amy.acceptanceLabel")}
              </dt>
              <dd>
                <ul className="space-y-1 text-[12px] leading-relaxed text-ink-muted">
                  {spec.acceptance.map((item) => (
                    <li key={item} className="flex items-start gap-2">
                      <span aria-hidden className="mt-[0.45rem] h-1 w-1 shrink-0 rounded-full bg-ink-subtle/60" />
                      <span>{item}</span>
                    </li>
                  ))}
                </ul>
              </dd>
            </div>
          )}
          <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
            <dt className="pt-2 text-[11px] text-ink-subtle">
              {t("amy.taskProfileLabel")}
            </dt>
            <dd className="min-w-0">
              <select
                aria-label={t("amy.taskProfileLabel")}
                className="a-input !py-1.5 text-[12px]"
                value={taskProfile}
                onChange={(event) =>
                  setTaskProfile(event.target.value === "deep_research" ? "deep_research" : "standard")
                }
              >
                <option value="standard">{t("amy.taskProfileStandard")}</option>
                <option value="deep_research">{t("amy.taskProfileDeepResearch")}</option>
              </select>
              {taskProfile === "deep_research" && (
                <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
                  {t("amy.taskProfileDeepResearchHint")}
                </p>
              )}
            </dd>
          </div>
          <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
            <dt className="pt-2 text-[11px] text-ink-subtle">
              {t("amy.deliveryLabel")}
            </dt>
            <dd className="min-w-0">
              <select
                aria-label={t("amy.deliveryLabel")}
                className="a-input !py-1.5 text-[12px]"
                value={preset}
                onChange={(event) => setPreset(event.target.value)}
              >
                {PA_DELIVERY_PRESETS.map((item) => (
                  <option key={item.id} value={item.id}>
                    {t(item.labelKey)}
                  </option>
                ))}
              </select>
              <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
                {t(presetHintKey)}
              </p>
            </dd>
          </div>
          <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
            <dt className="pt-2 text-[11px] text-ink-subtle">{t("amy.projectLabel")}</dt>
            <dd className="min-w-0">
              {projects.length > 0 ? (
                <select
                  aria-label={t("amy.projectLabel")}
                  className="a-input !py-1.5 text-[12px]"
                  value={projectId}
                  onChange={(event) => setProjectId(event.target.value)}
                >
                  {projects.map((project) => (
                    <option key={project.id} value={project.id}>
                      {project.name} · {project.root_path}
                    </option>
                  ))}
                </select>
              ) : (
                <div className="font-mono text-[11px] text-ink">
                  {String(spec.project_ref?.project_name ?? projectId ?? "—")}
                </div>
              )}
              {selectedProject && (
                <p className="mt-1 truncate font-mono text-[10px] text-ink-subtle">
                  {selectedProject.root_path}
                </p>
              )}
            </dd>
          </div>
          <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
            <dt className="pt-2 text-[11px] text-ink-subtle">
              {t("workbench.dispatchLabel")}
            </dt>
            <dd className="min-w-0">
              <select
                aria-label={t("workbench.dispatchLabel")}
                className="a-input !py-1.5 text-[12px]"
                value={dispatchMode}
                onChange={(event) => setDispatchMode(event.target.value as PaDispatchMode)}
              >
                {PA_DISPATCH_MODES.map((item) => (
                  <option key={item.id} value={item.id}>
                    {t(item.labelKey as never)}
                  </option>
                ))}
              </select>
              <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
                {t(currentDispatch.hintKey as never)} · {t("workbench.briefHint")}
              </p>
            </dd>
          </div>
          {memoryRefs.length > 0 && (
            <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
              <dt className="pt-0.5 text-[11px] text-ink-subtle">
                {t("amy.memoryCarryLabel")}
              </dt>
              <dd className="min-w-0">
                <ul className="space-y-1.5">
                  {memoryRefs.map((ref) => (
                    <li
                      key={contextRefKey(ref)}
                      className="flex items-start gap-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5"
                    >
                      <div className="min-w-0 flex-1">
                        <p className="text-[12px] leading-relaxed text-ink">
                          {contextRefLabel(ref)}
                        </p>
                        {(ref.memory_id || ref.event_id) && (
                          <p className="mt-0.5 font-mono text-[10px] text-ink-subtle">
                            {ref.memory_id || ref.event_id}
                          </p>
                        )}
                      </div>
                      <button
                        type="button"
                        aria-label={t("build.removeRef")}
                        className="shrink-0 text-ink-subtle hover:text-danger"
                        onClick={() => removeMemoryRef(ref)}
                      >
                        ×
                      </button>
                    </li>
                  ))}
                </ul>
                <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
                  {t("amy.memoryCarryHint")}
                </p>
              </dd>
            </div>
          )}
          <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
            <dt className="pt-0.5 text-[11px] text-ink-subtle">{t("amy.contextLabel")}</dt>
            <dd className="min-w-0">
              {otherRefs.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {otherRefs.map((ref, index) => (
                    <span
                      key={`${contextRefKey(ref)}-${index}`}
                      className="inline-flex items-center gap-1 rounded-full border border-line-subtle bg-surface-sunken px-2 py-0.5 text-[10px] text-ink-muted"
                    >
                      @{contextRefLabel(ref)}
                      <button
                        type="button"
                        aria-label={t("build.removeRef")}
                        className="text-ink-subtle hover:text-danger"
                        onClick={() => removeContextRefAt(contextRefs.indexOf(ref))}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}
              <button
                type="button"
                className="a-btn a-btn-outline mt-1.5 !px-2 !py-0.5 text-[11px]"
                onClick={() => setLocalRefsOpen(true)}
              >
                {t("amy.contextPickerButton")}
              </button>
            </dd>
          </div>
        </dl>

        <div className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-[--radius-lg] bg-surface-sunken/70 px-3 py-2 text-[10px] text-ink-subtle">
          <span>
            {t("amy.modelLine", {
              model: spec.model_binding,
              profile: spec.capability_profile,
            })}
          </span>
          <span className="h-3 w-px bg-line" aria-hidden />
          <span>{t("amy.policyLine", { policy: spec.approval_policy })}</span>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-line-subtle pt-3.5">
          <button
            type="button"
            className="a-btn a-btn-ghost !px-3 !py-1.5 text-[12px]"
            onClick={onCancel}
          >
            {t("amy.cancel")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-primary !px-3.5 !py-1.5 text-[12px]"
            disabled={busy}
            onClick={confirm}
          >
            {t("amy.confirmTask")}
          </button>
        </div>
      </div>
      <Modal
        open={localRefsOpen}
        onClose={() => setLocalRefsOpen(false)}
        title={t("amy.contextPickerTitle")}
        description={t("amy.contextPickerDesc")}
        width="max-w-2xl"
        footer={
          <div className="flex justify-end">
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              onClick={() => setLocalRefsOpen(false)}
            >
              {t("build.refsDone")}
            </button>
          </div>
        }
      >
        <div className="space-y-4">
          <ContextRefPicker
            workspaceId={projectId || undefined}
            contextRefs={contextRefs}
            onAdd={addLocalRef}
            showHeading={false}
          />
          <div className="border-t border-line-subtle pt-3">
            <LocalRefsPicker
              contextRefs={contextRefs}
              onAdd={addLocalRef}
              onRemoveRootRefs={removeRootContextRefs}
            />
          </div>
        </div>
      </Modal>
    </section>
  );
}
