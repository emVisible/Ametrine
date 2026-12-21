import { Link } from "react-router";
import { useI18n } from "../i18n/context";
import { AttentionCard } from "./AttentionCard";
import { PushToggle } from "./PushToggle";
import { reportStateKeyFor, stageKeyFor } from "./helpers";
import {
  useMobileConfig,
  useMobileInbox,
  useMobileRespondAttention,
} from "./useMobileQueries";

export function InboxPage() {
  const { t } = useI18n();
  const inbox = useMobileInbox();
  const config = useMobileConfig();
  const respond = useMobileRespondAttention();
  const data = inbox.data;

  return (
    <div className="space-y-4" data-testid="mobile-inbox">
      <PushToggle config={config.data} />

      {inbox.isLoading && !data && (
        <p className="a-card px-3 py-6 text-center text-[11px] text-ink-subtle">
          {t("common.loading")}
        </p>
      )}
      {inbox.isError && !data && (
        <div className="a-card space-y-2 px-3 py-4 text-center">
          <p role="alert" className="text-[11px] text-danger">
            {t("mobile.loadFailed", {
              msg: (inbox.error as Error).message,
            })}
          </p>
          <button
            type="button"
            className="a-btn a-btn-outline min-h-[44px]"
            onClick={() => void inbox.refetch()}
          >
            {t("common.retry")}
          </button>
        </div>
      )}

      {data && (
        <>
          <section className="space-y-2.5" data-testid="mobile-pending">
            <h2 className="flex items-baseline gap-2 text-[--text-sm] font-semibold text-ink">
              {t("mobile.pendingTitle")}
              <span className="text-[11px] font-normal text-ink-subtle">
                {data.attentions.length}
              </span>
            </h2>
            {respond.isError && (
              <p role="alert" className="text-[11px] leading-relaxed text-danger">
                {t("mobile.actionFailed", {
                  msg: (respond.error as Error).message,
                })}
              </p>
            )}
            {data.attentions.length === 0 ? (
              <p className="a-card px-3 py-4 text-center text-[11px] text-ink-subtle">
                {t("mobile.pendingEmpty")}
              </p>
            ) : (
              data.attentions.map((attention) => (
                <AttentionCard
                  key={attention.id}
                  attention={attention}
                  busy={respond.isPending}
                  onRespond={(body) =>
                    respond.mutate({ attentionId: attention.id, body })
                  }
                />
              ))
            )}
          </section>

          <section className="space-y-2" data-testid="mobile-tasks">
            <h2 className="flex items-baseline gap-2 text-[--text-sm] font-semibold text-ink">
              {t("mobile.tasksTitle")}
              <span className="text-[11px] font-normal text-ink-subtle">
                {data.tasks.length}
              </span>
            </h2>
            {data.tasks.length === 0 ? (
              <p className="a-card px-3 py-4 text-center text-[11px] text-ink-subtle">
                {t("mobile.tasksEmpty")}
              </p>
            ) : (
              data.tasks.map((task) => {
                const reportKey = reportStateKeyFor(task.latest_report?.state);
                return (
                  <Link
                    key={task.id}
                    to={`/m/tasks/${task.id}`}
                    className="a-card block space-y-1 p-3 transition-ui active:bg-surface-hover"
                    data-testid="mobile-task-row"
                  >
                    <div className="flex items-center gap-2">
                      <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink">
                        {task.title}
                      </span>
                      <span className="a-badge shrink-0 border-line bg-surface-sunken text-ink-muted">
                        {t(stageKeyFor(task.stage))}
                      </span>
                    </div>
                    {task.latest_report?.summary && (
                      <p className="line-clamp-2 text-[11px] leading-relaxed text-ink-muted">
                        {task.latest_report.summary}
                      </p>
                    )}
                    <p className="flex flex-wrap items-center gap-1.5 text-[10px] text-ink-subtle">
                      {reportKey && (
                        <span>{t(reportKey)}</span>
                      )}
                      {task.pending_attention && (
                        <span className="text-warning">
                          {t("mobile.needsYou")}
                        </span>
                      )}
                    </p>
                  </Link>
                );
              })
            )}
          </section>
        </>
      )}
    </div>
  );
}
