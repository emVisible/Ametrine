import { useState } from "react";
import type { PaTaskSpec } from "../../api/pa";
import type { BuildWorkspace } from "../../api/build";
import { useI18n } from "../../i18n/context";

export function TaskSpecCard({
  spec,
  projects = [],
  busy = false,
  onConfirm,
  onCancel,
}: {
  spec: PaTaskSpec;
  projects?: Pick<BuildWorkspace, "id" | "name" | "root_path">[];
  busy?: boolean;
  onConfirm: (spec: PaTaskSpec) => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const initialProject = String(spec.project_ref?.project_id ?? "");
  const [projectId, setProjectId] = useState(initialProject);
  const selectedProject = projects.find((item) => item.id === projectId);
  const contextRefs = spec.context_refs ?? [];

  return (
    <section className="a-card border-accent/40 p-3.5" data-testid="task-spec-card">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-[--text-sm] font-semibold text-ink">
          {t("isla.taskSpecTitle")}
        </h3>
        <span className="rounded-[--radius-sm] border border-line-subtle px-1.5 py-0.5 font-mono text-[10px] text-ink-subtle">
          Full
        </span>
      </div>
      <p className="mt-1 text-[11px] text-ink-subtle">{t("isla.taskSpecHint")}</p>

      <div className="mt-3 space-y-2">
        <div>
          <div className="text-[10px] text-ink-subtle">{t("isla.titleLabel")}</div>
          <div className="text-[--text-sm] font-medium text-ink">{spec.title}</div>
        </div>
        <div>
          <div className="text-[10px] text-ink-subtle">{t("isla.goalLabel")}</div>
          <p className="whitespace-pre-wrap text-[11px] leading-relaxed text-ink">
            {spec.goal}
          </p>
        </div>
        {spec.acceptance.length > 0 && (
          <div>
            <div className="text-[10px] text-ink-subtle">
              {t("isla.acceptanceLabel")}
            </div>
            <ul className="mt-0.5 list-inside list-disc text-[11px] text-ink-muted">
              {spec.acceptance.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        )}
        <div>
          <label className="block text-[10px] text-ink-subtle">
            {t("isla.projectLabel")}
            {projects.length > 0 ? (
              <select
                className="a-input mt-1"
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
              <div className="mt-0.5 font-mono text-[11px] text-ink">
                {String(spec.project_ref?.project_name ?? projectId ?? "—")}
              </div>
            )}
          </label>
          {selectedProject && (
            <p className="mt-0.5 truncate font-mono text-[10px] text-ink-subtle">
              {selectedProject.root_path}
            </p>
          )}
        </div>
        {contextRefs.length > 0 && (
          <div>
            <div className="text-[10px] text-ink-subtle">
              {t("isla.contextLabel")}
            </div>
            <div className="mt-1 flex flex-wrap gap-1.5">
              {contextRefs.map((ref, index) => (
                <span
                  key={`${ref.type}-${index}`}
                  className="rounded-[--radius-sm] border border-line-subtle bg-surface-sunken px-1.5 py-0.5 text-[10px] text-ink-muted"
                >
                  @{ref.label || ref.title || ref.path || ref.name || ref.type}
                </span>
              ))}
            </div>
          </div>
        )}
        <div className="flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-ink-subtle">
          <span>
            {t("isla.modelLine", {
              model: spec.model_binding,
              profile: spec.capability_profile,
            })}
          </span>
          <span>{t("isla.policyLine", { policy: spec.approval_policy })}</span>
        </div>
      </div>

      <div className="mt-3 flex flex-wrap justify-end gap-2">
        <button type="button" className="a-btn a-btn-outline !py-1 text-[11px]" onClick={onCancel}>
          {t("isla.cancel")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-primary !py-1 text-[11px]"
          disabled={busy}
          onClick={() =>
            onConfirm({
              ...spec,
              project_ref: { ...spec.project_ref, project_id: projectId || undefined },
            })
          }
        >
          {t("isla.confirmTask")}
        </button>
      </div>
    </section>
  );
}
