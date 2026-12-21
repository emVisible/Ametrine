import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { useConfirm } from "../hooks/useConfirm";
import { useI18n } from "../i18n/context";
import type { MobileControlBody } from "../api/mobile";
import { AttentionCard } from "./AttentionCard";
import {
  controlActionKey,
  formatLocalTime,
  isMobileControlAction,
  reportStateKeyFor,
  stageKeyFor,
} from "./helpers";
import {
  useMobileControlTask,
  useMobileRespondAttention,
  useMobileTask,
} from "./useMobileQueries";

export function TaskDetailPage({ taskId }: { taskId: string | undefined }) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const task = useMobileTask(taskId);
  const control = useMobileControlTask();
  const respond = useMobileRespondAttention();
  const [steerText, setSteerText] = useState("");
  const [waiverReason, setWaiverReason] = useState("");
  const detail = task.data;

  const runControl = (body: MobileControlBody) => {
    if (!taskId) return;
    control.mutate({ taskId, body });
  };

  const askStop = async () => {
    const ok = await confirm({
      title: t("mobile.stopConfirmTitle"),
      message: t("mobile.stopConfirmMessage"),
      confirmLabel: t("mobile.actionStop"),
      cancelLabel: t("common.cancel"),
      tone: "danger",
    });
    if (ok) runControl({ action: "stop" });
  };

  const submitSteer = (event: FormEvent) => {
    event.preventDefault();
    const text = steerText.trim();
    if (!text || control.isPending) return;
    runControl({ action: "steer", text });
  };

  const submitWaiver = (event: FormEvent) => {
    event.preventDefault();
    const reason = waiverReason.trim();
    if (!reason || control.isPending) return;
    runControl({
      action: "done",
      meta: { preflight_override_reason: reason },
    });
  };

  const backLink = (
    <Link
      to="/m"
      className="inline-flex min-h-[44px] items-center gap-1 text-[11px] text-ink-subtle"
    >
      ← {t("mobile.backToInbox")}
    </Link>
  );

  if (task.isLoading && !detail) {
    return (
      <div className="space-y-3">
        {backLink}
        <p className="a-card px-3 py-6 text-center text-[11px] text-ink-subtle">
          {t("common.loading")}
        </p>
      </div>
    );
  }
  if (task.isError && !detail) {
    return (
      <div className="space-y-3">
        {backLink}
        <div className="a-card space-y-2 px-3 py-4 text-center">
          <p role="alert" className="text-[11px] text-danger">
            {t("mobile.loadFailed", { msg: (task.error as Error).message })}
          </p>
          <button
            type="button"
            className="a-btn a-btn-outline min-h-[44px]"
            onClick={() => void task.refetch()}
          >
            {t("common.retry")}
          </button>
        </div>
      </div>
    );
  }
  if (!detail) return <div className="space-y-3">{backLink}</div>;

  const actions = (detail.allowed_actions || []).filter(isMobileControlAction);
  const preflightFailed = !!detail.preflight && !detail.preflight.ok;
  const reportKey = reportStateKeyFor(detail.latest_report?.state);
  const pendingAttentions = detail.pending_attention
    ? [detail.pending_attention]
    : detail.attentions.filter((item) => item.status === "pending");

  return (
    <div className="space-y-4" data-testid="mobile-task-detail">
      {backLink}

      <section className="a-card space-y-2 p-3.5">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="min-w-0 flex-1 text-[--text-base] font-semibold text-ink">
            {detail.title}
          </h1>
          <span className="a-badge border-line bg-surface-sunken text-ink-muted">
            {t(stageKeyFor(detail.stage))}
          </span>
        </div>
        {detail.goal && (
          <p className="whitespace-pre-wrap text-[12px] leading-relaxed text-ink-muted">
            {detail.goal}
          </p>
        )}
        {detail.acceptance.length > 0 && (
          <ul className="space-y-0.5 text-[11px] leading-relaxed text-ink-subtle">
            {detail.acceptance.map((item, index) => (
              <li key={index}>· {item}</li>
            ))}
          </ul>
        )}
      </section>

      {pendingAttentions.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-[--text-sm] font-semibold text-ink">
            {t("mobile.pendingTitle")}
          </h2>
          {respond.isError && (
            <p role="alert" className="text-[11px] leading-relaxed text-danger">
              {t("mobile.actionFailed", {
                msg: (respond.error as Error).message,
              })}
            </p>
          )}
          {pendingAttentions.map((attention) => (
            <AttentionCard
              key={attention.id}
              attention={attention}
              busy={respond.isPending}
              onRespond={(body) =>
                respond.mutate({ attentionId: attention.id, body })
              }
            />
          ))}
        </section>
      )}

      <section className="a-card space-y-2 p-3.5" data-testid="mobile-task-report">
        <div className="flex items-center gap-2">
          <h2 className="flex-1 text-[--text-sm] font-semibold text-ink">
            {t("mobile.reportTitle")}
          </h2>
          {reportKey && (
            <span className="a-badge border-line bg-surface-sunken text-ink-muted">
              {t(reportKey)}
            </span>
          )}
        </div>
        {detail.latest_report ? (
          <>
            <p className="whitespace-pre-wrap text-[12px] leading-relaxed text-ink-muted">
              {detail.latest_report.summary || t("mobile.reportEmpty")}
            </p>
            {detail.latest_report.next_action && (
              <p className="text-[11px] text-ink-subtle">
                {detail.latest_report.next_action}
              </p>
            )}
          </>
        ) : (
          <p className="text-[11px] text-ink-subtle">
            {t("mobile.noReport")}
          </p>
        )}
      </section>

      {preflightFailed && detail.preflight && (
        <section
          className="space-y-2 rounded-[--radius-md] border border-warning-border bg-warning-soft/60 p-3.5"
          data-testid="mobile-preflight"
        >
          <h2 className="text-[12px] font-semibold text-warning">
            {t("mobile.preflightFailedTitle")}
          </h2>
          <ul className="space-y-0.5 text-[11px] leading-relaxed text-ink-muted">
            {detail.preflight.findings.map((item, index) => (
              <li key={`${item.code}-${index}`}>· {item.message}</li>
            ))}
          </ul>
          {actions.includes("done") && (
            <form className="space-y-2" onSubmit={submitWaiver}>
              <input
                className="a-input min-h-[44px]"
                value={waiverReason}
                onChange={(event) => setWaiverReason(event.target.value)}
                placeholder={t("mobile.waiverPlaceholder")}
                aria-label={t("mobile.waiverPlaceholder")}
                maxLength={500}
              />
              <button
                type="submit"
                className="a-btn a-btn-outline min-h-[44px] w-full justify-center"
                disabled={control.isPending || !waiverReason.trim()}
              >
                {t("mobile.waiveAndDone")}
              </button>
            </form>
          )}
        </section>
      )}

      {actions.length > 0 && (
        <section className="a-card space-y-2.5 p-3.5" data-testid="mobile-task-actions">
          <h2 className="text-[--text-sm] font-semibold text-ink">
            {t("mobile.actionsTitle")}
          </h2>
          {control.isError && (
            <p role="alert" className="text-[11px] leading-relaxed text-danger">
              {t("mobile.actionFailed", {
                msg: (control.error as Error).message,
              })}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            {actions.map((action) => {
              if (action === "steer") return null;
              if (action === "done" && preflightFailed) return null;
              return (
                <button
                  key={action}
                  type="button"
                  className={`a-btn min-h-[44px] flex-1 justify-center ${
                    action === "stop"
                      ? "a-btn-outline text-danger"
                      : "a-btn-primary"
                  }`}
                  disabled={control.isPending}
                  onClick={() => {
                    if (action === "stop") void askStop();
                    else runControl({ action });
                  }}
                >
                  {t(controlActionKey(action))}
                </button>
              );
            })}
          </div>
          {actions.includes("steer") && (
            <form className="flex items-end gap-2" onSubmit={submitSteer}>
              <input
                className="a-input min-h-[44px] flex-1"
                value={steerText}
                onChange={(event) => setSteerText(event.target.value)}
                placeholder={t("mobile.steerPlaceholder")}
                aria-label={t("mobile.steerPlaceholder")}
                maxLength={2000}
              />
              <button
                type="submit"
                className="a-btn a-btn-outline min-h-[44px] shrink-0 justify-center"
                disabled={control.isPending || !steerText.trim()}
              >
                {t("mobile.sendSteer")}
              </button>
            </form>
          )}
        </section>
      )}

      {detail.evidence.length > 0 && (
        <section className="space-y-2" data-testid="mobile-task-evidence">
          <h2 className="text-[--text-sm] font-semibold text-ink">
            {t("mobile.evidenceTitle")}
          </h2>
          <ul className="space-y-1.5">
            {detail.evidence.map((item, index) => (
              <li
                key={item.id || index}
                className="a-card space-y-0.5 px-3 py-2 text-[11px]"
              >
                <div className="flex items-center gap-2">
                  <span className="a-badge border-line bg-surface-sunken text-ink-muted">
                    {item.kind || t("mobile.kindGeneric")}
                  </span>
                  {item.created_at && (
                    <span className="text-[10px] text-ink-subtle">
                      {formatLocalTime(item.created_at)}
                    </span>
                  )}
                </div>
                {item.summary && (
                  <p className="whitespace-pre-wrap leading-relaxed text-ink-muted">
                    {item.summary}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {detail.events.length > 0 && (
        <section className="space-y-2" data-testid="mobile-task-events">
          <h2 className="text-[--text-sm] font-semibold text-ink">
            {t("mobile.eventsTitle")}
          </h2>
          <ul className="a-card divide-y divide-line-subtle px-3">
            {detail.events
              .slice()
              .reverse()
              .map((event, index) => (
                <li
                  key={`${event.seq ?? index}-${event.type ?? ""}`}
                  className="flex items-center gap-2 py-2 text-[11px]"
                >
                  <span className="min-w-0 flex-1 truncate font-mono text-[10px] text-ink-muted">
                    {event.type}
                  </span>
                  {event.created_at && (
                    <span className="shrink-0 text-[10px] text-ink-subtle">
                      {formatLocalTime(event.created_at)}
                    </span>
                  )}
                </li>
              ))}
          </ul>
        </section>
      )}
    </div>
  );
}
