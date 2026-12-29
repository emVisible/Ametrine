import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  getAgentHealth,
  getAgentPolicy,
  updateAgentMode,
  updateAgentPolicy,
  type AgentMode,
  type AgentPermission,
  type AgentPolicy,
} from "../api/agent";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import { useIsAdmin } from "../hooks/useAuth";
import { useToast } from "../hooks/useToast";
import { buildPolicyPatch } from "./agentPolicyModel";

const GROUP_LABELS: Record<string, MsgKey> = {
  web: "settings.agentGroupWeb",
  filesystem: "settings.agentGroupFilesystem",
  shell: "settings.agentGroupShell",
  jobs_schedule: "settings.agentGroupJobs",
  skills_plugins: "settings.agentGroupSkills",
  planning_goals: "settings.agentGroupPlanning",
  interaction: "settings.agentGroupInteraction",
  documents: "settings.agentGroupDocuments",
  ametrine: "settings.agentGroupAmetrine",
};
const GROUP_ORDER = [
  "web",
  "filesystem",
  "shell",
  "jobs_schedule",
  "skills_plugins",
  "planning_goals",
  "interaction",
  "documents",
  "ametrine",
];

function RuntimeStatus({
  runtime,
}: {
  runtime: {
    runtime_present: boolean;
    build_bound: boolean;
    build_degraded: boolean;
    reason: string;
  };
}) {
  const { t } = useI18n();
  if (!runtime.runtime_present) {
    return (
      <p className="rounded-[--radius-md] border border-warning-border bg-warning-soft px-3 py-2 text-[11px] text-warning">
        {t("settings.agentRuntimeMissing")}
      </p>
    );
  }
  if (!runtime.build_bound) {
    return (
      <p className="rounded-[--radius-md] border border-warning-border bg-warning-soft px-3 py-2 text-[11px] text-warning">
        {t("settings.agentBuildMissing")}
      </p>
    );
  }
  if (runtime.build_degraded) {
    return (
      <p className="rounded-[--radius-md] border border-warning-border bg-warning-soft px-3 py-2 text-[11px] text-warning">
        {t("settings.agentBuildDegraded", { reason: runtime.reason })}
      </p>
    );
  }
  return (
    <p className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2 text-[11px] text-success">
      {t("settings.agentRuntimeOk")}
    </p>
  );
}

function AdminPolicyForm({
  initial,
  disabled,
  saving,
  onSave,
}: {
  initial: AgentPolicy;
  disabled: boolean;
  saving: boolean;
  onSave: (patch: Record<string, unknown>) => void;
}) {
  const { t } = useI18n();
  const [mode, setMode] = useState<AgentMode>(initial.mode);
  const [tools, setTools] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(
      Object.entries(initial.tool_groups).map(([k, v]) => [k, Boolean(v.enabled)]),
    ),
  );
  const [permission, setPermission] = useState<AgentPermission>(initial.permission);
  const [maxPermission, setMaxPermission] = useState<AgentPermission>(initial.max_permission);
  const [approval, setApproval] = useState(initial.approval_policy);
  const [fallback, setFallback] = useState(initial.fallback_on_unavailable);
  const [allowSwitch, setAllowSwitch] = useState(initial.allow_user_mode_switch);

  const groups = [
    ...GROUP_ORDER.filter((key) => key in tools),
    ...Object.keys(tools).filter((key) => !GROUP_ORDER.includes(key)),
  ];

  return (
    <section className="a-card space-y-3 p-4" data-testid="agent-admin-form">
      <div>
        <h2 className="text-[--text-base] font-semibold text-ink">
          {t("settings.agentTitle")}
        </h2>
        <p className="mt-1 text-[11px] text-ink-subtle">{t("settings.agentDesc")}</p>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="flex flex-col gap-1 text-[11px] text-ink-muted">
          <span>{t("settings.agentMode")}</span>
          <select
            className="a-input text-[12px]"
            value={mode}
            onChange={(event) => setMode(event.target.value as AgentMode)}
          >
            <option value="agent">{t("settings.agentModeAgent")}</option>
            <option value="chat">{t("settings.agentModeChat")}</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-ink-muted">
          <span>{t("settings.agentPermission")}</span>
          <select
            className="a-input text-[12px]"
            value={permission}
            onChange={(event) => setPermission(event.target.value as AgentPermission)}
          >
            <option value="read-only">{t("settings.agentPermissionReadOnly")}</option>
            <option value="workspace-write">{t("settings.agentPermissionWorkspace")}</option>
            <option value="danger-full-access">{t("settings.agentPermissionDanger")}</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-ink-muted">
          <span>{t("settings.agentMaxPermission")}</span>
          <select
            className="a-input text-[12px]"
            value={maxPermission}
            onChange={(event) => setMaxPermission(event.target.value as AgentPermission)}
          >
            <option value="read-only">{t("settings.agentPermissionReadOnly")}</option>
            <option value="workspace-write">{t("settings.agentPermissionWorkspace")}</option>
            <option value="danger-full-access">{t("settings.agentPermissionDanger")}</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-ink-muted">
          <span>{t("settings.agentApproval")}</span>
          <select
            className="a-input text-[12px]"
            value={approval}
            onChange={(event) =>
              setApproval(event.target.value as AgentPolicy["approval_policy"])
            }
          >
            <option value="ask">{t("settings.agentApprovalAsk")}</option>
            <option value="never">{t("settings.agentApprovalNever")}</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-ink-muted">
          <span>{t("settings.agentFallback")}</span>
          <select
            className="a-input text-[12px]"
            value={fallback}
            onChange={(event) =>
              setFallback(event.target.value as AgentPolicy["fallback_on_unavailable"])
            }
          >
            <option value="chat_degraded">{t("settings.agentFallbackChat")}</option>
            <option value="error">{t("settings.agentFallbackError")}</option>
          </select>
        </label>
      </div>

      <fieldset>
        <legend className="mb-1.5 text-[11px] text-ink-muted">
          {t("settings.agentToolGroups")}
        </legend>
        <div className="grid gap-1.5 sm:grid-cols-2">
          {groups.map((group) => (
            <label
              key={group}
              className="flex items-center gap-2 rounded-[--radius-sm] text-[12px] text-ink"
            >
              <input
                type="checkbox"
                checked={Boolean(tools[group])}
                onChange={(event) =>
                  setTools((prev) => ({ ...prev, [group]: event.target.checked }))
                }
              />
              <span>{t(GROUP_LABELS[group] ?? "settings.agentToolGroups")}</span>
            </label>
          ))}
        </div>
      </fieldset>

      <label className="flex items-center gap-2 text-[12px] text-ink">
        <input
          type="checkbox"
          checked={allowSwitch}
          onChange={(event) => setAllowSwitch(event.target.checked)}
        />
        <span>{t("settings.agentAllowSwitch")}</span>
      </label>

      <div>
        <button
          type="button"
          className="a-btn a-btn-primary !py-1.5 text-[12px]"
          disabled={disabled || saving}
          onClick={() =>
            onSave(
              buildPolicyPatch({
                mode,
                tools,
                permission,
                maxPermission,
                approval,
                fallback,
                allowSwitch,
              }),
            )
          }
        >
          {t("settings.agentSave")}
        </button>
      </div>
    </section>
  );
}

export function AgentPolicyPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const isAdmin = useIsAdmin();
  const [error, setError] = useState<string | null>(null);

  const query = useQuery({
    queryKey: ["agent", "policy"],
    queryFn: getAgentPolicy,
  });
  const healthQuery = useQuery({
    queryKey: ["agent", "health"],
    queryFn: getAgentHealth,
  });

  const savePolicy = useMutation({
    mutationFn: (patch: Record<string, unknown>) => updateAgentPolicy(patch),
    onSuccess: () => {
      setError(null);
      toast(t("settings.agentSaved"), "success");
      void queryClient.invalidateQueries({ queryKey: ["agent", "policy"] });
    },
    onError: (err: Error) =>
      setError(t("settings.agentSaveFailed", { msg: err.message || "unknown" })),
  });

  const saveMode = useMutation({
    mutationFn: (mode: AgentMode) => updateAgentMode(mode),
    onSuccess: () => {
      setError(null);
      toast(t("settings.agentModeSaved"), "success");
      void queryClient.invalidateQueries({ queryKey: ["agent", "policy"] });
    },
    onError: (err: Error) =>
      setError(t("settings.agentSaveFailed", { msg: err.message || "unknown" })),
  });

  if (query.isLoading) {
    return (
      <section className="a-card p-4 text-[12px] text-ink-subtle">
        {t("settings.loadingAccount")}
      </section>
    );
  }
  if (query.isError || !query.data) {
    return (
      <section className="a-card p-4 text-[12px] text-danger">
        {t("settings.agentLoadFailed", {
          msg: (query.error as Error | null)?.message || "unknown",
        })}
      </section>
    );
  }
  const data = query.data;
  const effective = data.effective;
  const adminPolicy = data.admin_policy;
  const health = healthQuery.data;
  const runningWorkers = health?.workers.filter((w) => w.alive).length ?? 0;
  const mutationError = ((savePolicy as { error?: Error | null }).error ||
    (saveMode as { error?: Error | null }).error) as Error | null;
  const displayError =
    error ||
    (mutationError
      ? t("settings.agentSaveFailed", { msg: mutationError.message || "unknown" })
      : null);

  return (
    <div className="space-y-4" data-testid="agent-policy-panel">
      <RuntimeStatus runtime={data.runtime} />
      {health && (
        <section
          className="a-card space-y-1 p-4 text-[11px] text-ink-muted"
          data-testid="agent-health"
        >
          <h2 className="text-[--text-base] font-semibold text-ink">
            {t("settings.agentHealthTitle")}
          </h2>
          <p>
            {t("settings.agentHealthJobs", {
              pending: health.jobs.pending,
              failed: health.jobs.failed,
            })}
          </p>
          <p>
            {t("settings.agentHealthEffects", {
              pending: health.effects.pending,
              failed: health.effects.failed,
            })}
          </p>
          <p>{t("settings.agentHealthAttention", { n: health.attention.pending })}</p>
          <p>{t("settings.agentHealthSessions", { n: health.sessions.active_hidden })}</p>
          {health.workers_visible ? (
            <p>
              {t("settings.agentHealthWorkers", {
                running: runningWorkers,
                total: health.workers.length,
              })}
            </p>
          ) : (
            <p className="text-ink-subtle">{t("settings.agentHealthWorkersHidden")}</p>
          )}
        </section>
      )}
      {displayError && (
        <p className="rounded-[--radius-md] bg-danger-soft px-3 py-2 text-[11px] text-danger">
          {displayError}
        </p>
      )}
      <section className="a-card space-y-2 p-4">
        <h2 className="text-[--text-base] font-semibold text-ink">
          {t("settings.agentUserMode")}
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label={t("settings.agentUserMode")}
            className="a-input !w-auto text-[12px]"
            value={effective.mode}
            disabled={!data.user_mode_allowed || saveMode.isPending}
            onChange={(event) => saveMode.mutate(event.target.value as AgentMode)}
          >
            <option value="agent">{t("settings.agentModeAgent")}</option>
            <option value="chat">{t("settings.agentModeChat")}</option>
          </select>
          <span className="text-[11px] text-ink-subtle">
            {t("settings.agentEffective", {
              mode:
                effective.mode === "agent"
                  ? t("settings.agentModeAgent")
                  : t("settings.agentModeChat"),
            })}
          </span>
          {!data.user_mode_allowed && (
            <span className="text-[11px] text-warning">
              {t("settings.agentModeSwitchDisabled")}
            </span>
          )}
        </div>
        <p className="text-[11px] text-ink-subtle">
          {t("settings.agentReadOnlyNote", {
            mode: effective.mode,
            permission: effective.permission,
            approval: effective.approval_policy,
          })}
        </p>
      </section>
      {isAdmin && adminPolicy ? (
        <AdminPolicyForm
          key={JSON.stringify(adminPolicy)}
          initial={adminPolicy}
          disabled={savePolicy.isPending}
          saving={savePolicy.isPending}
          onSave={(patch) => savePolicy.mutate(patch)}
        />
      ) : (
        <p className="text-[11px] text-ink-subtle">{t("settings.agentAdminOnly")}</p>
      )}
    </div>
  );
}

export default AgentPolicyPanel;
