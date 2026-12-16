import type { PaTrigger } from "../../api/pa";
import { useI18n } from "../../i18n/context";

export function ProactiveCandidateCard({
  trigger,
  busy = false,
  onAction,
}: {
  trigger: PaTrigger;
  busy?: boolean;
  onAction?: (action: "dispatch" | "dismiss" | "observe" | "stop") => void;
}) {
  const { t } = useI18n();
  const meta = trigger.meta ?? {};
  const proposed = (meta.proposed_spec ?? null) as Record<string, unknown> | null;
  const why = String(meta.why ?? meta.reason ?? "");
  const sourceTitle = String(meta.source_title ?? trigger.kind);
  const active = ["would_create", "observed", "new"].includes(trigger.status);
  return (
    <article
      className="a-card border-accent/30 p-3.5"
      data-testid="pa-candidate-card"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded-[--radius-sm] border border-accent/40 px-1.5 py-0.5 text-[10px] text-accent-ink">
          {trigger.status}
        </span>
        <span className="min-w-0 flex-1 truncate text-[--text-sm] font-medium text-ink">
          {trigger.title || trigger.id}
        </span>
        <span className="truncate text-[10px] text-ink-subtle">{sourceTitle}</span>
      </div>
      <p className="mt-2 whitespace-pre-wrap text-[11px] leading-relaxed text-ink-muted">
        {trigger.text}
      </p>
      {why && (
        <div className="mt-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px]">
          <span className="text-[10px] text-ink-subtle">{t("isla.candidateWhy")}：</span>
          <span className="text-ink-muted">{why}</span>
        </div>
      )}
      {proposed && (
        <div className="mt-2 text-[11px]">
          <div className="text-[10px] text-ink-subtle">{t("isla.candidateSuggested")}</div>
          <div className="font-medium text-ink">{String(proposed.title ?? "")}</div>
          <p className="mt-0.5 line-clamp-3 whitespace-pre-wrap text-ink-muted">
            {String(proposed.goal ?? "")}
          </p>
        </div>
      )}
      {trigger.task_id && (
        <div className="mt-2 font-mono text-[10px] text-ink-subtle">
          task: {trigger.task_id}
        </div>
      )}
      {onAction && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {active && (
            <>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={busy}
                onClick={() => onAction("dispatch")}
              >
                {t("isla.candidateDispatch")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                disabled={busy}
                onClick={() => onAction("observe")}
              >
                {t("isla.candidateObserve")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-ghost !py-1 text-[11px]"
                disabled={busy}
                onClick={() => onAction("dismiss")}
              >
                {t("isla.candidateDismiss")}
              </button>
            </>
          )}
          {trigger.status === "dispatched" && (
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px] text-danger"
              disabled={busy}
              onClick={() => onAction("stop")}
            >
              {t("isla.candidateStop")}
            </button>
          )}
        </div>
      )}
    </article>
  );
}
