import type { PaTask } from "../../api/pa";
import { useI18n } from "../../i18n/context";
import { PreflightFindings } from "./PreflightFindings";
import {
  PA_ACTION_KEY,
  PA_CONTROL_ACTIONS,
  paDeliveryPresetLabel,
  paReportStateText,
  paStageDetailText,
  paStageKey,
  paStageTone,
} from "../../utils/pa";

export function TaskCard({
  task,
  busy = false,
  onControl,
}: {
  task: PaTask;
  busy?: boolean;
  onControl?: (action: "continue" | "retry" | "stop" | "done", meta?: Record<string, unknown>) => void;
}) {
  const { t } = useI18n();
  const report = task.latest_report;
  const contract = task.deliverable_contract;
  const stageLabel = t(paStageKey(task.stage));
  const detailLabel = paStageDetailText(task.stage_detail, t);
  const reportStateLabel = paReportStateText(report?.state, t);
  const actions = (task.allowed_actions ?? []).filter((action) =>
    PA_CONTROL_ACTIONS.has(action),
  ) as ("continue" | "retry" | "stop" | "done")[];
  const preflightBlocked =
    !!task.preflight &&
    !task.preflight.ok &&
    (task.preflight.findings?.length ?? 0) > 0;
  const visibleActions = actions.filter(
    (action) => !(action === "done" && preflightBlocked),
  );

  return (
    <article className="a-card p-3.5" data-testid="pa-task-card">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="min-w-0 flex-1 truncate text-[--text-sm] font-semibold text-ink">
          {task.title}
        </h3>
        <span
          className={`a-badge ${
            paStageTone(task.stage) === "accent"
              ? "border-accent/40 bg-accent-soft text-accent-ink"
              : paStageTone(task.stage) === "warning"
                ? "border-warning/40 bg-warning-soft text-warning"
                : paStageTone(task.stage) === "danger"
                  ? "border-danger-border bg-danger-soft text-danger"
                  : paStageTone(task.stage) === "success"
                    ? "border-success/40 bg-success-soft text-success"
                    : "border-line bg-surface text-ink-muted"
          }`}
        >
          {stageLabel}
          {detailLabel && detailLabel !== stageLabel ? ` · ${detailLabel}` : ""}
        </span>
      </div>

      {task.pending_attention && (
        <p className="mt-2 rounded-[--radius-md] border border-amber-300/60 bg-amber-50/60 px-2.5 py-1.5 text-[11px] text-ink-muted dark:border-amber-500/30 dark:bg-amber-950/20">
          {task.pending_attention.human_action}
        </p>
      )}

      <div className="mt-2">
        <div className="text-[10px] text-ink-subtle">{t("amy.reportLabel")}</div>
        {report ? (
          <>
            <p className="mt-0.5 whitespace-pre-wrap text-[11px] leading-relaxed text-ink-muted">
              {report.summary}
            </p>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-[10px] text-ink-subtle">
              {reportStateLabel && (
                <span className="rounded-full border border-line-subtle bg-surface-sunken px-1.5 py-0.5 text-ink-muted">
                  {reportStateLabel}
                </span>
              )}
              {report.next_action && <span>· {report.next_action}</span>}
            </div>
          </>
        ) : (
          <p className="mt-0.5 text-[11px] text-ink-subtle">{t("amy.noReport")}</p>
        )}
      </div>

      {contract && (
        <p className="mt-2 text-[10px] text-ink-subtle">
          <span className="rounded-full border border-line-subtle bg-surface-sunken px-2 py-0.5">
            {t("amy.deliveryBadge", {
              preset: paDeliveryPresetLabel(contract.preset, t),
              version: contract.version,
            })}
          </span>
        </p>
      )}

      <PreflightFindings
        preflight={task.preflight}
        busy={busy}
        onWaive={
          onControl && actions.includes("done")
            ? () =>
                onControl("done", {
                  preflight_override_reason: t("amy.preflightOverrideReason"),
                })
            : undefined
        }
      />

      <div className="mt-3 flex flex-wrap items-center gap-2">
        {task.build_session_id && (
          <a
            href={`/build/${task.build_session_id}`}
            className="a-btn a-btn-ghost !px-2 !py-1 text-[11px]"
          >
            {t("amy.viewSession")}
          </a>
        )}
        <span className="flex-1" />
        {onControl &&
          visibleActions.map((action) => (
            <button
              key={action}
              type="button"
              className={`a-btn !py-1 text-[11px] ${
                action === "stop" ? "a-btn-outline text-danger" : "a-btn-primary"
              }`}
              disabled={busy}
              onClick={() => onControl(action)}
            >
              {t(PA_ACTION_KEY[action] ?? "amy.actionContinue")}
            </button>
          ))}
      </div>
    </article>
  );
}
