import { useMemo } from "react";
import { Link, useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { activityAPI } from "../../api/activity";
import { paAPI, type PaAttention, type PaAttentionRespond } from "../../api/pa";
import { AttentionCard } from "../pa/AttentionCard";
import { ProactiveCandidateCard } from "../pa/ProactiveCandidateCard";
import { useI18n } from "../../i18n/context";
import { useToast } from "../../hooks/useToast";
import { activityKindKey } from "../../utils/activity";
import { splitAmyTasks, withTaskDrawerParam } from "../../utils/amy";
import { paStageKey, paStageTone } from "../../utils/pa";
import { AmyThread } from "./AmyThread";

function stageDotClass(stage: string): string {
  const tone = paStageTone(stage);
  if (tone === "accent") return "bg-accent";
  if (tone === "warning") return "bg-warning";
  if (tone === "danger") return "bg-danger";
  if (tone === "success") return "bg-success";
  return "bg-ink-subtle";
}

function formatClock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function RailError({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="flex items-start gap-2 rounded-[--radius-md] border border-danger/20 bg-danger-soft px-2.5 py-1.5 text-[11px] text-danger">
      <span className="min-w-0 flex-1">{message}</span>
      <button
        type="button"
        className="shrink-0 underline underline-offset-2 hover:no-underline"
        onClick={onRetry}
      >
        {t("common.retry")}
      </button>
    </div>
  );
}

export function AmyWorkspace({
  active = true,
  initialDraft,
}: {
  active?: boolean;
  initialDraft?: string;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const openTaskDrawer = (taskId: string) => {
    setSearchParams(withTaskDrawerParam(searchParams, taskId), { replace: true });
  };

  const tasks = useQuery({
    queryKey: ["pa", "tasks", 50],
    queryFn: () => paAPI.listTasks({ limit: 50 }),
    enabled: active,
    refetchInterval: active ? 2500 : false,
  });
  const pendingAttention = useQuery({
    queryKey: ["pa", "attention", "pending"],
    queryFn: () => paAPI.listAttention({ status: "pending", limit: 100 }),
    enabled: active,
    refetchInterval: active ? 2000 : false,
  });
  const candidates = useQuery({
    queryKey: ["pa", "candidates"],
    queryFn: () => paAPI.listTriggers({ status: "inbox", limit: 50 }),
    enabled: active,
    refetchInterval: active ? 4000 : false,
  });
  const activityToday = useQuery({
    queryKey: ["activity", "today"],
    queryFn: activityAPI.today,
    enabled: active,
    refetchInterval: active ? 60_000 : false,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "attention"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "candidates"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "health"] });
    queryClient.invalidateQueries({ queryKey: ["activity", "today"] });
  };

  const respond = useMutation({
    mutationFn: ({ id, body }: { id: string; body: PaAttentionRespond }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });

  const candidateAction = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "dispatch" | "dismiss" | "observe" | "stop" }) =>
      paAPI.triggerAction(id, action),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });

  const items = useMemo(() => tasks.data?.items ?? [], [tasks.data]);
  const { active: activeTasks, ended: endedTasks } = useMemo(() => splitAmyTasks(items), [items]);
  const attentionItems: PaAttention[] = pendingAttention.data?.items ?? [];
  const candidateItems = candidates.data?.items ?? [];
  const activityItems = activityToday.data?.items ?? [];

  const showAttention = attentionItems.length > 0 || pendingAttention.isError;
  const showTasks = tasks.isError || activeTasks.length > 0 || endedTasks.length > 0;
  const showCandidates = candidateItems.length > 0 || candidates.isError;
  const showActivity = activityItems.length > 0;
  const hasContent = showAttention || showTasks || showCandidates || showActivity;
  const railLoading =
    tasks.isLoading ||
    pendingAttention.isLoading ||
    candidates.isLoading ||
    activityToday.isLoading;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 xl:flex-row xl:gap-5 xl:overflow-hidden">
      <section className="flex min-h-0 min-w-0 flex-1 flex-col xl:flex-1">
        <AmyThread initialDraft={initialDraft} />
      </section>

      <aside
        aria-label={t("amy.railAria")}
        className="max-h-[38dvh] shrink-0 space-y-6 overflow-y-auto overscroll-contain pb-1 xl:max-h-none xl:min-h-0 xl:w-[19rem] xl:pr-1 2xl:w-[21rem]"
      >
        {showAttention && (
          <section className="space-y-2">
            <div className="flex items-center gap-2">
              <h2 className="a-section-title">{t("amy.attentionTitle")}</h2>
              <span className="rounded-full bg-warning-soft px-1.5 py-0.5 text-[10px] font-medium text-warning tnum">
                {attentionItems.length}
              </span>
            </div>
            {pendingAttention.isError ? (
              <RailError
                message={t("amy.loadFailed", { msg: (pendingAttention.error as Error).message })}
                onRetry={() => void pendingAttention.refetch()}
              />
            ) : (
              <div className="space-y-2.5">
                {attentionItems.map((item) => (
                  <AttentionCard
                    key={item.id}
                    attention={item}
                    busy={respond.isPending}
                    onRespond={(body) => respond.mutate({ id: item.id, body })}
                  />
                ))}
              </div>
            )}
          </section>
        )}

        {showTasks && (
          <section className="space-y-2">
            <div className="flex items-center gap-2">
              <h2 className="a-section-title">{t("amy.viewTasks")}</h2>
              <span className="text-[11px] font-medium text-ink-subtle tnum">{activeTasks.length}</span>
            </div>
            {tasks.isError ? (
              <RailError
                message={t("amy.loadFailed", { msg: (tasks.error as Error).message })}
                onRetry={() => void tasks.refetch()}
              />
            ) : activeTasks.length === 0 ? (
              <p className="text-[11px] text-ink-subtle">{t("amy.noActiveTasks")}</p>
            ) : (
              <ul className="divide-y divide-line-subtle overflow-hidden rounded-[--radius-xl] border border-line-subtle bg-surface shadow-card">
                {activeTasks.map((task) => (
                  <li key={task.id}>
                    <button
                      type="button"
                      onClick={() => openTaskDrawer(task.id)}
                      className="flex w-full items-start gap-2.5 px-3 py-2 text-left transition-colors hover:bg-surface-sunken"
                    >
                      <span
                        aria-hidden
                        className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${stageDotClass(task.stage)}`}
                      />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-[11px] font-medium text-ink">
                          {task.title}
                        </span>
                        <span className="mt-0.5 block truncate text-[10px] text-ink-subtle">
                          {t(paStageKey(task.stage))}
                          {task.latest_report?.summary ? ` · ${task.latest_report.summary}` : ""}
                        </span>
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {endedTasks.length > 0 && (
              <details className="text-[11px] text-ink-subtle">
                <summary className="cursor-pointer select-none hover:text-ink-muted">
                  {t("amy.historyTitle")} {endedTasks.length}
                </summary>
                <ul className="mt-1.5 space-y-1">
                  {endedTasks.slice(0, 6).map((task) => (
                    <li key={task.id}>
                      <button
                        type="button"
                        onClick={() => openTaskDrawer(task.id)}
                        className="flex w-full items-center gap-2 px-1 text-left hover:text-accent-ink"
                      >
                        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${stageDotClass(task.stage)}`} />
                        <span className="min-w-0 flex-1 truncate">{task.title}</span>
                        <span className="text-[10px]">{t(paStageKey(task.stage))}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </section>
        )}

        {showCandidates && (
          <section className="space-y-2">
            <div className="flex items-center gap-2">
              <h2 className="a-section-title">{t("amy.candidatesTitle")}</h2>
              <span className="text-[11px] font-medium text-ink-subtle tnum">{candidateItems.length}</span>
            </div>
            {candidates.isError ? (
              <RailError
                message={t("amy.loadFailed", { msg: (candidates.error as Error).message })}
                onRetry={() => void candidates.refetch()}
              />
            ) : (
              <div className="space-y-2.5">
                {candidateItems.map((candidate) => (
                  <ProactiveCandidateCard
                    key={candidate.id}
                    trigger={candidate}
                    busy={candidateAction.isPending}
                    onAction={(action) => candidateAction.mutate({ id: candidate.id, action })}
                  />
                ))}
              </div>
            )}
          </section>
        )}

        {showActivity && (
          <details className="border-t border-line-subtle pt-3 text-[11px] text-ink-subtle">
            <summary className="cursor-pointer select-none hover:text-ink-muted">
              {t("amy.todayActivity")} {activityItems.length}
            </summary>
            <ul className="mt-2 space-y-2.5">
              {activityItems.map((item) => {
                const target = item.session_id
                  ? `/build/${item.session_id}`
                  : item.conversation_id
                    ? `/amy?thread=${item.conversation_id}`
                    : null;
                return (
                  <li key={item.id} className="flex items-start gap-2">
                    <span className="w-9 shrink-0 pt-0.5 font-mono text-[10px] text-ink-subtle tnum">
                      {formatClock(item.occurred_at)}
                    </span>
                    <span className="min-w-0 flex-1">
                      {target ? (
                        <Link to={target} className="line-clamp-2 text-ink hover:text-accent-ink hover:underline">
                          {item.summary}
                        </Link>
                      ) : (
                        <span className="line-clamp-2 text-ink">{item.summary}</span>
                      )}
                      <span className="mt-0.5 block text-[10px] text-ink-subtle">
                        {t(activityKindKey(item.kind))}
                      </span>
                    </span>
                  </li>
                );
              })}
            </ul>
          </details>
        )}

        {!hasContent && (
          <div className="rounded-[--radius-xl] border border-line-subtle bg-surface px-4 py-3.5 shadow-card">
            <p className="flex items-center gap-2 text-[11px] font-medium text-ink-muted">
              <span className="h-1.5 w-1.5 rounded-full bg-success" aria-hidden />
              {t("amy.railQuietTitle")}
            </p>
            <p className="mt-1 text-[11px] leading-relaxed text-ink-subtle">
              {railLoading ? t("common.loading") : t("amy.railStandby")}
            </p>
          </div>
        )}
      </aside>
    </div>
  );
}
