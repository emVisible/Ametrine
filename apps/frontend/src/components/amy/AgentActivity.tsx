import { useState } from "react";
import type {
  AmyAgentInteraction,
  AmyAgentToolEvent,
  AmyInteractionRespondBody,
  AmyTurnMeta,
} from "../../api/amy";
import { useI18n } from "../../i18n/context";
import {
  agentToolRows,
  answerResponseBody,
  approvalResponseBody,
  normalizedOptions,
  optionResponseBody,
} from "./agentTurn";

function permissionLabel(
  permission: string | undefined,
  t: (key: import("../../i18n").MsgKey, vars?: Record<string, string | number>) => string,
): string {
  if (permission === "read-only") return t("settings.agentPermissionReadOnly");
  if (permission === "danger-full-access") return t("settings.agentPermissionDanger");
  if (permission === "workspace-write") return t("settings.agentPermissionWorkspace");
  return permission || "";
}

export function AgentModeBadge({ turn }: { turn: AmyTurnMeta }) {
  const { t } = useI18n();
  const mode = turn.agent_mode;
  if (!mode) return null;
  const isAgent = mode === "agent";
  const isDegraded = mode === "degraded";
  const label = isAgent
    ? t("amy.agent.modeAgent")
    : isDegraded
      ? t("amy.agent.modeDegraded")
      : t("amy.agent.modeChatOnly");
  const baseClass = isAgent
    ? "border-accent-border/70 bg-accent-soft text-accent-ink"
    : isDegraded
      ? "border-warning/50 bg-warning-soft text-warning"
      : "border-line-subtle bg-surface-sunken text-ink-muted";
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-1.5" data-testid="amy-agent-status">
      <span
        className={`inline-flex shrink-0 items-center rounded-full border px-1.5 py-0.5 text-[10px] ${baseClass}`}
        title={isDegraded && turn.agent_reason ? turn.agent_reason : undefined}
      >
        {label}
      </span>
      {isAgent && (turn.agent_workspace_name || turn.agent_workspace_id) && (
        <span className="max-w-[12rem] truncate rounded-full border border-line-subtle bg-surface px-1.5 py-0.5 text-[10px] text-ink-muted">
          {t("amy.agent.workspaceLabel", {
            name: turn.agent_workspace_name || turn.agent_workspace_id || "",
          })}
        </span>
      )}
      {isAgent && turn.agent_permission && (
        <span className="shrink-0 rounded-full border border-line-subtle bg-surface px-1.5 py-0.5 text-[10px] text-ink-muted">
          {t("amy.agent.permissionLabel", {
            permission: permissionLabel(turn.agent_permission, t),
          })}
        </span>
      )}
      {isDegraded && turn.agent_reason && (
        <span className="min-w-0 max-w-full truncate text-[10px] text-ink-muted">
          {t("amy.agent.degradedReason", { reason: turn.agent_reason })}
        </span>
      )}
      {isAgent && turn.agent_model_degraded && (
        <span
          className="inline-flex shrink-0 items-center rounded-full border border-warning-border bg-warning-soft px-1.5 py-0.5 text-[10px] text-warning"
          title={
            turn.agent_model_degraded_reason
              ? t("amy.agent.modelDegradedReason", {
                  reason: turn.agent_model_degraded_reason,
                })
              : t("amy.agent.modelDegraded")
          }
        >
          {t("amy.agent.modelDegraded")}
        </span>
      )}
    </span>
  );
}

export function AgentToolList({
  events,
  streaming = false,
}: {
  events?: AmyAgentToolEvent[];
  streaming?: boolean;
}) {
  const { t } = useI18n();
  const rows = agentToolRows(events);
  if (rows.length === 0) return null;
  return (
    <details
      className="mt-2 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken px-3 py-2 text-[11px] text-ink-muted"
      data-testid="amy-agent-tools"
      open={streaming ? true : undefined}
    >
      <summary className="cursor-pointer select-none font-medium text-ink">
        {t("amy.agent.toolsTitle", { n: rows.length })}
      </summary>
      <ul className="mt-1.5 space-y-1">
        {rows.map((row, index) => {
          const statusKey =
            row.status === "running"
              ? "amy.agent.toolRunning"
              : row.status === "error"
                ? "amy.agent.toolError"
                : "amy.agent.toolDone";
          const dot =
            row.status === "running"
              ? "bg-accent animate-pulse"
              : row.status === "error"
                ? "bg-danger"
                : "bg-success";
          return (
            <li key={`${row.call_id}-${index}`} className="flex min-w-0 items-start gap-2">
              <span
                aria-hidden
                className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${dot}`}
              />
              <span className="min-w-0 flex-1 break-words">
                <span className="font-mono text-[10px] text-ink">{row.name}</span>
                <span className="ml-1.5 text-[10px] text-ink-subtle">{t(statusKey)}</span>
                {(row.resultSummary || row.summary) && (
                  <span className="ml-1.5 text-[10px] text-ink-muted">
                    {row.resultSummary || row.summary}
                  </span>
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </details>
  );
}

export function AgentInteractionCard({
  interaction,
  onRespond,
}: {
  interaction: AmyAgentInteraction;
  onRespond: (
    interactionId: string,
    body: AmyInteractionRespondBody,
  ) => Promise<void> | void;
}) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [answer, setAnswer] = useState("");
  const isApproval = interaction.kind === "approval";
  const isQuestion = interaction.kind === "question";
  const status = interaction.status || "pending";
  const pending = status === "pending";
  const options = normalizedOptions(interaction);
  const statusText =
    status === "answered"
      ? t("amy.agent.interactionAnswered")
      : status === "cancelled"
        ? t("amy.agent.interactionCancelled")
        : status === "timed_out"
          ? t("amy.agent.interactionTimedOut")
          : t("amy.agent.statusPending");

  const submit = async (body: AmyInteractionRespondBody) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await onRespond(interaction.interaction_id, body);
    } catch (err) {
      setError(
        t("amy.agent.interactionFailed", {
          msg: (err as Error).message || t("amy.agent.respondFailed"),
        }),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <article
      className="mt-2 rounded-[--radius-lg] border border-amber-300/60 bg-surface p-3 text-[11px] dark:border-amber-500/30"
      data-testid="amy-interaction-card"
      data-kind={interaction.kind}
      data-status={status}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded-[--radius-sm] border border-amber-300/60 px-1.5 py-0.5 text-[10px] text-amber-700 dark:border-amber-500/30 dark:text-amber-300">
          {isApproval ? t("amy.agent.approvalKind") : isQuestion ? t("amy.agent.questionKind") : interaction.kind}
        </span>
        <span className="text-[10px] text-ink-subtle">{statusText}</span>
      </div>
      <p className="mt-1.5 whitespace-pre-wrap text-[--text-sm] text-ink">
        {interaction.human_action}
      </p>
      {pending && isApproval && (
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="a-btn a-btn-outline !py-1 text-[11px]"
            disabled={busy}
            onClick={() => void submit(approvalResponseBody("rejected"))}
          >
            {t("amy.agent.reject")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-danger !py-1 text-[11px]"
            disabled={busy}
            onClick={() => void submit(approvalResponseBody("allowed-once"))}
          >
            {t("amy.agent.allowOnce")}
          </button>
        </div>
      )}
      {pending && !isApproval && (
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          {isQuestion &&
            options.map((option) => (
              <button
                key={option.value}
                type="button"
                className="a-btn a-btn-ghost !py-1 text-[11px]"
                disabled={busy}
                onClick={() => void submit(optionResponseBody(option.value))}
              >
                {option.label}
              </button>
            ))}
          <div className="flex min-w-[12rem] flex-1 items-center gap-1.5">
            <input
              className="a-input !py-1 text-[11px]"
              placeholder={t("amy.agent.answerPlaceholder")}
              value={answer}
              onChange={(event) => setAnswer(event.target.value)}
            />
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              disabled={busy || !answer.trim()}
              onClick={() => {
                const text = answer.trim();
                if (!text) return;
                void submit(answerResponseBody(text));
                setAnswer("");
              }}
            >
              {t("amy.agent.submitAnswer")}
            </button>
          </div>
        </div>
      )}
      {error && <p className="mt-2 text-[10px] text-danger">{error}</p>}
    </article>
  );
}
