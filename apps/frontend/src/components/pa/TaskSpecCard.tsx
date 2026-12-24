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
  networkSummary,
  taskNetworkDraft,
  taskNetworkPayload,
  taskNetworkValid,
  toTaskNetworkChoice,
  type TaskNetworkChoice,
} from "../../utils/amy";
import {
  confirmedTaskSpec,
  PA_DELIVERY_PRESETS,
  paDeliveryPreset,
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
  const [networkChoice, setNetworkChoice] = useState<TaskNetworkChoice>(
    () => taskNetworkDraft(spec.network).choice,
  );
  const [networkHosts, setNetworkHosts] = useState(
    () => taskNetworkDraft(spec.network).hostsText,
  );
  const [preset, setPreset] = useState(
    () => spec.deliverable_preset || "standard",
  );
  const [taskProfile, setTaskProfile] = useState<"standard" | "deep_research">(
    () => spec.task_profile === "deep_research" ? "deep_research" : "standard",
  );
  const presetHintKey = paDeliveryPreset(preset).hintKey;
  const selectedProject = projects.find((item) => item.id === projectId);
  const projectNetwork = selectedProject?.capabilities?.network ?? null;
  const networkOk = taskNetworkValid(networkChoice, networkHosts);
  const [contextRefs, setContextRefs] = useState<BuildContextRef[]>(
    () => spec.context_refs ?? [],
  );
  const [localRefsOpen, setLocalRefsOpen] = useState(false);
  const memoryRefs = contextRefs.filter((ref) => ref.type === "personal_quote");
  const otherRefs = contextRefs.filter((ref) => ref.type !== "personal_quote");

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

  const chooseNetwork = (next: TaskNetworkChoice) => {
    setNetworkChoice(next);
    if (
      next === "allowlist" &&
      !networkHosts.trim() &&
      projectNetwork?.mode === "allowlist" &&
      (projectNetwork.hosts?.length ?? 0) > 0
    ) {
      setNetworkHosts(projectNetwork.hosts.join("\n"));
    }
  };

  const confirm = () => {
    const network = taskNetworkPayload(networkChoice, networkHosts);
    onConfirm(
      confirmedTaskSpec(
        { ...spec, task_profile: taskProfile },
        contextRefs,
        projectId,
        preset,
        network,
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
                        {ref.event_id && (
                          <p className="mt-0.5 font-mono text-[10px] text-ink-subtle">
                            {ref.event_id}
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
          <div className="grid gap-1 sm:grid-cols-[4.25rem_minmax(0,1fr)] sm:gap-3">
            <dt className="pt-2 text-[11px] text-ink-subtle">{t("amy.networkLabel")}</dt>
            <dd className="min-w-0">
              <select
                aria-label={t("amy.networkLabel")}
                className="a-input !py-1.5 text-[12px]"
                value={networkChoice}
                onChange={(event) => chooseNetwork(toTaskNetworkChoice(event.target.value))}
              >
                <option value="inherit">{t("amy.netInherit")}</option>
                <option value="off">{t("amy.netOff")}</option>
                <option value="allowlist">{t("amy.netAllowlist")}</option>
                <option value="full">{t("amy.netFull")}</option>
              </select>
              {networkChoice === "inherit" && (
                <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
                  {t("amy.netProjectCurrent", {
                    value: projectNetwork
                      ? networkSummary(projectNetwork, t)
                      : t("amy.netUnknown"),
                  })}
                </p>
              )}
              {networkChoice === "allowlist" && (
                <div className="mt-2">
                  <textarea
                    className="a-input min-h-[4.5rem] font-mono text-[11px]"
                    placeholder={t("amy.netHostsPlaceholder")}
                    value={networkHosts}
                    onChange={(event) => setNetworkHosts(event.target.value)}
                  />
                  <p
                    className={`mt-1 text-[10px] ${
                      networkOk ? "text-ink-subtle" : "text-warning"
                    }`}
                  >
                    {networkOk ? t("amy.netAllowlistHint") : t("amy.netHostsRequired")}
                  </p>
                </div>
              )}
              {networkChoice === "full" && (
                <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
                  {t("amy.netFullHint")}
                </p>
              )}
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
            disabled={busy || !networkOk}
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
