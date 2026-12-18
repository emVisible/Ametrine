import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { activityAPI } from "../../api/activity";
import { paAPI, type PaAttention, type PaAttentionRespond } from "../../api/pa";
import { AttentionCard } from "../pa/AttentionCard";
import { IslaBrief } from "../pa/IslaBrief";
import { PaHealthBanner } from "../pa/PaHealthBanner";
import { ProactiveCandidateCard } from "../pa/ProactiveCandidateCard";
import { TaskCard } from "../pa/TaskCard";
import { ErrorNotice } from "../chat";
import { BookIcon, CheckIcon, LayersIcon } from "../icons";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import { useToast } from "../../hooks/useToast";
import { activityKindKey } from "../../utils/activity";
import { buildIslaBrief, splitIslaTasks } from "../../utils/isla";
import { paStageKey, paStageTone } from "../../utils/pa";
import { IslaThread } from "./IslaThread";

type IslaMobileView = "flow" | "attention" | "tasks" | "candidates";

const MOBILE_VIEWS: { key: IslaMobileView; labelKey: MsgKey }[] = [
  { key: "flow", labelKey: "isla.viewFlow" },
  { key: "attention", labelKey: "isla.attentionTitle" },
  { key: "tasks", labelKey: "isla.viewTasks" },
  { key: "candidates", labelKey: "isla.viewCandidates" },
];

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

export function IslaWorkspace({ active = true }: { active?: boolean }) {
  const { t, lang } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [mobileView, setMobileView] = useState<IslaMobileView>("flow");
  const [activityExpanded, setActivityExpanded] = useState(false);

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
  const health = useQuery({
    queryKey: ["pa", "health"],
    queryFn: paAPI.health,
    enabled: active,
    refetchInterval: active ? 10_000 : false,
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

  const control = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "continue" | "retry" | "stop" | "done" }) =>
      paAPI.controlTask(id, { action }),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast(t("isla.taskFailed", { msg: error.message }), "error"),
  });

  const respond = useMutation({
    mutationFn: ({ id, body }: { id: string; body: PaAttentionRespond }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast(t("isla.taskFailed", { msg: error.message }), "error"),
  });

  const candidateAction = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "dispatch" | "dismiss" | "observe" | "stop" }) =>
      paAPI.triggerAction(id, action),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast(t("isla.taskFailed", { msg: error.message }), "error"),
  });

  const items = useMemo(() => tasks.data?.items ?? [], [tasks.data]);
  const { active: activeTasks, ended: endedTasks } = useMemo(() => splitIslaTasks(items), [items]);
  const attentionItems: PaAttention[] = pendingAttention.data?.items ?? [];
  const candidateItems = candidates.data?.items ?? [];
  const activityItems = activityToday.data?.items ?? [];
  const visibleActivity = activityExpanded ? activityItems : activityItems.slice(0, 6);
  const runningTasks = items.filter(
    (task) => task.stage === "queued" || task.stage === "working",
  );
  const brief = buildIslaBrief(items, attentionItems.length, candidateItems.length);
  const dateLabel = new Intl.DateTimeFormat(lang === "zh-CN" ? "zh-CN" : "en-US", {
    month: "long",
    day: "numeric",
    weekday: "short",
  }).format(new Date());

  const scrollToSection = (focus: "pending" | "active" | "candidates") => {
    const view: Exclude<IslaMobileView, "flow"> =
      focus === "pending" ? "attention" : focus === "active" ? "tasks" : "candidates";
    setMobileView(view);
    window.setTimeout(() => {
      document
        .getElementById(
          view === "attention"
            ? "isla-rail-attention"
            : view === "tasks"
              ? "isla-rail-tasks"
              : "isla-rail-candidates",
        )
        ?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }, 0);
  };

  const scrollToTask = (id: string) => {
    setMobileView("flow");
    window.setTimeout(() => {
      document.getElementById(`isla-task-${id}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 0);
  };

  const railSectionClass = (view: Exclude<IslaMobileView, "flow">) =>
    `${mobileView === view ? "block" : "hidden"} lg:block`;

  return (
    <div className="flex flex-1 flex-col">
      <div className="space-y-4">
        {health.data && <PaHealthBanner items={health.data.items} />}
        <IslaBrief counts={brief} dateLabel={dateLabel} onSelect={scrollToSection} />
      </div>

      <div
        role="group"
        aria-label={t("isla.mobileViews")}
        className="mt-4 flex gap-1 overflow-x-auto rounded-[--radius-lg] border border-line bg-surface p-1 lg:hidden"
      >
        {MOBILE_VIEWS.map((item) => {
          const count =
            item.key === "attention"
              ? attentionItems.length
              : item.key === "tasks"
                ? runningTasks.length
                : item.key === "candidates"
                  ? candidateItems.length
                  : null;
          const selected = mobileView === item.key;
          return (
            <button
              key={item.key}
              type="button"
              aria-pressed={selected}
              onClick={() => setMobileView(item.key)}
              className={`inline-flex min-w-0 flex-1 shrink-0 items-center justify-center gap-1.5 rounded-[--radius-md] px-2.5 py-1.5 text-[11px] font-medium transition-colors ${
                selected
                  ? "bg-surface-sunken text-ink shadow-card"
                  : "text-ink-muted hover:text-ink"
              }`}
            >
              <span className="truncate">{t(item.labelKey)}</span>
              {count !== null && count > 0 && (
                <span
                  className={`rounded-full px-1.5 text-[10px] tnum ${
                    item.key === "attention"
                      ? "bg-warning-soft text-warning"
                      : "bg-surface-sunken text-ink-subtle"
                  }`}
                >
                  {count}
                </span>
              )}
            </button>
          );
        })}
      </div>

      <div className="mt-4 grid min-w-0 flex-1 gap-5 lg:grid-cols-[minmax(0,1fr)_20rem] xl:grid-cols-[minmax(0,1fr)_23rem]">
        <section
          className={`min-w-0 ${mobileView === "flow" ? "block" : "hidden"} lg:block`}
          aria-label={t("isla.flowTitle")}
        >
          <div className="space-y-5">
            <IslaThread />

            <section aria-label={t("isla.tasksTitle")}>
              <div className="mb-2.5">
                <h2 className="text-[--text-sm] font-semibold text-ink">{t("isla.flowTitle")}</h2>
                <p className="mt-0.5 text-[11px] text-ink-subtle">{t("isla.flowDesc")}</p>
              </div>
              {tasks.isLoading ? (
                <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
              ) : tasks.isError ? (
                <ErrorNotice
                  message={t("isla.loadFailed", { msg: (tasks.error as Error).message })}
                  onRetry={() => void tasks.refetch()}
                />
              ) : (
                <div className="space-y-3">
                  {activeTasks.map((task) => (
                    <div key={task.id} id={`isla-task-${task.id}`}>
                      <TaskCard
                        task={task}
                        busy={control.isPending}
                        onControl={(action) => control.mutate({ id: task.id, action })}
                      />
                    </div>
                  ))}
                  {activeTasks.length === 0 && (
                    <p className="rounded-[--radius-xl] border border-dashed border-line bg-surface px-4 py-5 text-center text-[11px] text-ink-subtle">
                      {t("isla.tasksEmpty")}
                    </p>
                  )}
                  {endedTasks.length > 0 && (
                    <details className="a-card overflow-hidden">
                      <summary className="cursor-pointer px-3.5 py-2.5 text-[11px] font-medium text-ink-muted hover:text-ink">
                        {t("isla.historyTitle")}
                        <span className="ml-1.5 rounded-full bg-surface-sunken px-1.5 py-0.5 text-[10px] font-normal text-ink-subtle tnum">
                          {endedTasks.length}
                        </span>
                      </summary>
                      <div className="space-y-2.5 border-t border-line-subtle p-3">
                        {endedTasks.slice(0, 6).map((task) => (
                          <TaskCard
                            key={task.id}
                            task={task}
                            busy={control.isPending}
                            onControl={(action) => control.mutate({ id: task.id, action })}
                          />
                        ))}
                      </div>
                    </details>
                  )}
                </div>
              )}
            </section>

            <section aria-label={t("isla.todayActivity")}>
              <div className="mb-2 flex items-center gap-2">
                <h2 className="text-[--text-sm] font-semibold text-ink">{t("isla.todayActivity")}</h2>
                <span className="rounded-full bg-surface-sunken px-1.5 py-0.5 text-[10px] text-ink-subtle tnum">
                  {activityItems.length}
                </span>
              </div>
              {activityToday.isLoading ? (
                <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
              ) : activityToday.isError ? (
                <p className="text-[11px] text-danger">
                  {t("isla.loadFailed", { msg: (activityToday.error as Error).message })}
                </p>
              ) : activityItems.length === 0 ? (
                <p className="rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/50 px-3 py-2 text-[11px] text-ink-subtle">
                  {t("isla.activityEmptyToday")}
                </p>
              ) : (
                <div className="a-card overflow-hidden">
                  <ul className="divide-y divide-line-subtle">
                    {visibleActivity.map((item) => {
                      const target = item.session_id
                        ? `/build/${item.session_id}`
                        : item.conversation_id
                          ? item.payload?.mode === "isla"
                            ? `/isla?thread=${item.conversation_id}`
                            : `/rag/${item.conversation_id}`
                          : null;
                      return (
                        <li key={item.id} className="flex items-start gap-2.5 px-3.5 py-2 text-[11px]">
                          <span className="w-11 shrink-0 pt-0.5 font-mono text-[10px] text-ink-subtle tnum">
                            {formatClock(item.occurred_at)}
                          </span>
                          <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-accent/70" aria-hidden />
                          <span className="w-12 shrink-0 truncate text-[10px] text-ink-subtle">
                            {t(activityKindKey(item.kind))}
                          </span>
                          {target ? (
                            <Link
                              to={target}
                              className="min-w-0 flex-1 truncate text-ink hover:text-accent-ink hover:underline"
                            >
                              {item.summary}
                            </Link>
                          ) : (
                            <span className="min-w-0 flex-1 truncate text-ink">{item.summary}</span>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                  {activityItems.length > 6 && (
                    <div className="border-t border-line-subtle px-3.5 py-1.5">
                      <button
                        type="button"
                        className="text-[10px] font-medium text-ink-subtle hover:text-accent-ink"
                        onClick={() => setActivityExpanded((value) => !value)}
                      >
                        {activityExpanded
                          ? t("isla.showLessActivity")
                          : t("isla.showAllActivity", { n: activityItems.length })}
                      </button>
                    </div>
                  )}
                </div>
              )}
            </section>
          </div>
        </section>

        <aside
          aria-label={t("isla.railAria")}
          className={`min-w-0 space-y-4 ${
            mobileView === "flow" ? "hidden" : "block"
          } lg:sticky lg:top-4 lg:block lg:max-h-[calc(100vh-6rem)] lg:self-start lg:overflow-y-auto lg:pr-0.5`}
        >
          <section
            id="isla-rail-attention"
            className={`space-y-2 ${railSectionClass("attention")}`}
          >
            <div className="flex items-center gap-2">
              <h2 className="a-section-title">{t("isla.attentionTitle")}</h2>
              <span className="rounded-full bg-surface-sunken px-1.5 py-0.5 text-[10px] text-ink-subtle tnum">
                {attentionItems.length}
              </span>
            </div>
            {pendingAttention.isError ? (
              <div className="flex items-center gap-2 text-[11px] text-danger">
                <span className="min-w-0 flex-1">
                  {t("isla.loadFailed", { msg: (pendingAttention.error as Error).message })}
                </span>
                <button
                  type="button"
                  className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                  onClick={() => void pendingAttention.refetch()}
                >
                  {t("common.retry")}
                </button>
              </div>
            ) : attentionItems.length === 0 ? (
              <p className="rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/50 px-3 py-2 text-[11px] text-ink-subtle">
                {t("isla.attentionEmpty")}
              </p>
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

          <section
            id="isla-rail-tasks"
            className={`space-y-2 ${railSectionClass("tasks")}`}
          >
            <div className="flex items-center gap-2">
              <h2 className="a-section-title">{t("isla.viewTasks")}</h2>
              <span className="rounded-full bg-surface-sunken px-1.5 py-0.5 text-[10px] text-ink-subtle tnum">
                {runningTasks.length}
              </span>
            </div>
            {runningTasks.length === 0 ? (
              <p className="rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/50 px-3 py-2 text-[11px] text-ink-subtle">
                {t("isla.noActiveTasks")}
              </p>
            ) : (
              <div className="space-y-1.5">
                {runningTasks.map((task) => (
                  <button
                    key={task.id}
                    type="button"
                    title={t("isla.viewTaskAria", { title: task.title })}
                    onClick={() => scrollToTask(task.id)}
                    className="flex w-full items-start gap-2 rounded-[--radius-md] border border-line-subtle bg-surface px-2.5 py-2 text-left transition-colors hover:border-line-strong hover:bg-surface-sunken"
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
                ))}
              </div>
            )}
          </section>

          <section
            id="isla-rail-candidates"
            className={`space-y-2 ${railSectionClass("candidates")}`}
          >
            <div className="flex items-center gap-2">
              <h2 className="a-section-title">{t("isla.candidatesTitle")}</h2>
              <span className="rounded-full bg-surface-sunken px-1.5 py-0.5 text-[10px] text-ink-subtle tnum">
                {candidateItems.length}
              </span>
            </div>
            {candidates.isError ? (
              <div className="flex items-center gap-2 text-[11px] text-danger">
                <span className="min-w-0 flex-1">
                  {t("isla.loadFailed", { msg: (candidates.error as Error).message })}
                </span>
                <button
                  type="button"
                  className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                  onClick={() => void candidates.refetch()}
                >
                  {t("common.retry")}
                </button>
              </div>
            ) : candidateItems.length === 0 ? (
              <p className="rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/50 px-3 py-2 text-[11px] text-ink-subtle">
                {t("isla.candidatesEmpty")}
              </p>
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

          <section className="hidden space-y-2 lg:block">
            <h2 className="a-section-title">{t("isla.railQuick")}</h2>
            <div className="a-card divide-y divide-line-subtle overflow-hidden">
              <Link
                to="/isla?tab=memory"
                className="flex items-center gap-2 px-3 py-2 text-[11px] text-ink-muted transition-colors hover:bg-surface-sunken hover:text-ink"
              >
                <BookIcon className="h-3.5 w-3.5 text-ink-subtle" />
                {t("isla.memoryLibrary")}
              </Link>
              <Link
                to="/isla?tab=timeline"
                className="flex items-center gap-2 px-3 py-2 text-[11px] text-ink-muted transition-colors hover:bg-surface-sunken hover:text-ink"
              >
                <CheckIcon className="h-3.5 w-3.5 text-ink-subtle" />
                {t("isla.timelineLink")}
              </Link>
              <Link
                to="/isla?tab=workbench"
                className="flex items-center gap-2 px-3 py-2 text-[11px] text-ink-muted transition-colors hover:bg-surface-sunken hover:text-ink"
              >
                <LayersIcon className="h-3.5 w-3.5 text-ink-subtle" />
                {t("isla.workbenchLink")}
              </Link>
            </div>
          </section>
        </aside>
      </div>
    </div>
  );
}
