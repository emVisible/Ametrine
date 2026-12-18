import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { activityAPI } from "../../api/activity";
import { paAPI, type PaAttention, type PaAttentionRespond } from "../../api/pa";
import { AttentionCard } from "../pa/AttentionCard";
import { IslaBrief } from "../pa/IslaBrief";
import { PaHealthBanner } from "../pa/PaHealthBanner";
import { ProactiveCandidateCard } from "../pa/ProactiveCandidateCard";
import { ErrorNotice } from "../chat";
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

  const railSectionClass = (view: Exclude<IslaMobileView, "flow">) =>
    `${mobileView === view ? "block" : "hidden"} lg:block`;

  return (
    <div className="flex flex-col">
      <div className="space-y-3">
        {health.data && <PaHealthBanner items={health.data.items} />}
        <IslaBrief counts={brief} dateLabel={dateLabel} onSelect={scrollToSection} />
      </div>

      <div
        role="group"
        aria-label={t("isla.mobileViews")}
        className="mt-3 flex gap-1 overflow-x-auto rounded-[--radius-lg] border border-line bg-surface p-1 lg:hidden"
      >
        {MOBILE_VIEWS.map((item) => {
          const count =
            item.key === "attention"
              ? attentionItems.length
              : item.key === "tasks"
                ? activeTasks.length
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
                selected ? "bg-surface-sunken text-ink shadow-card" : "text-ink-muted hover:text-ink"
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

      <div className="mt-3 grid min-w-0 gap-5 lg:grid-cols-[minmax(0,1fr)_19rem] xl:grid-cols-[minmax(0,1fr)_22rem]">
        <section
          className={`min-w-0 ${mobileView === "flow" ? "block" : "hidden"} lg:block`}
          aria-label={t("isla.flowTitle")}
        >
          <IslaThread />
        </section>

        <aside
          aria-label={t("isla.railAria")}
          className={`min-w-0 space-y-5 ${
            mobileView === "flow" ? "hidden" : "block"
          } lg:block`}
        >
          <section id="isla-rail-attention" className={`space-y-2 ${railSectionClass("attention")}`}>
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
              <p className="text-[11px] text-ink-subtle">{t("isla.attentionEmpty")}</p>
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

          <section id="isla-rail-tasks" className={`space-y-2 ${railSectionClass("tasks")}`}>
            <div className="flex items-center gap-2">
              <h2 className="a-section-title">{t("isla.viewTasks")}</h2>
              <span className="rounded-full bg-surface-sunken px-1.5 py-0.5 text-[10px] text-ink-subtle tnum">
                {activeTasks.length}
              </span>
              <Link
                to="/isla?tab=workbench"
                className="ml-auto text-[10px] text-ink-subtle hover:text-accent-ink hover:underline"
              >
                {t("isla.workbenchLink")}
              </Link>
            </div>
            {tasks.isError ? (
              <ErrorNotice
                message={t("isla.loadFailed", { msg: (tasks.error as Error).message })}
                onRetry={() => void tasks.refetch()}
              />
            ) : activeTasks.length === 0 ? (
              <p className="text-[11px] text-ink-subtle">{t("isla.noActiveTasks")}</p>
            ) : (
              <ul className="a-card divide-y divide-line-subtle overflow-hidden">
                {activeTasks.map((task) => (
                  <li key={task.id}>
                    <Link
                      to="/isla?tab=workbench"
                      className="flex items-start gap-2.5 px-3 py-2 text-left transition-colors hover:bg-surface-sunken"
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
                    </Link>
                  </li>
                ))}
              </ul>
            )}
            {endedTasks.length > 0 && (
              <details className="text-[11px] text-ink-subtle">
                <summary className="cursor-pointer select-none hover:text-ink-muted">
                  {t("isla.historyTitle")} {endedTasks.length}
                </summary>
                <ul className="mt-1.5 space-y-1">
                  {endedTasks.slice(0, 6).map((task) => (
                    <li key={task.id} className="flex items-center gap-2 px-1">
                      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${stageDotClass(task.stage)}`} />
                      <span className="min-w-0 flex-1 truncate">{task.title}</span>
                      <span className="text-[10px]">{t(paStageKey(task.stage))}</span>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </section>

          {candidateItems.length > 0 && (
            <section id="isla-rail-candidates" className={`space-y-2 ${railSectionClass("candidates")}`}>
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

          <details className="border-t border-line-subtle pt-2 text-[11px] text-ink-subtle">
            <summary className="cursor-pointer select-none hover:text-ink-muted">
              {t("isla.todayActivity")} {activityItems.length}
            </summary>
            {activityToday.isLoading ? (
              <p className="mt-1.5 text-[11px] text-ink-subtle">{t("common.loading")}</p>
            ) : activityToday.isError ? (
              <p className="mt-1.5 text-[11px] text-danger">
                {t("isla.loadFailed", { msg: (activityToday.error as Error).message })}
              </p>
            ) : activityItems.length === 0 ? (
              <p className="mt-1.5 text-[11px] text-ink-subtle">{t("isla.activityEmptyToday")}</p>
            ) : (
              <ul className="mt-1.5 max-h-56 space-y-1.5 overflow-y-auto pr-1">
                {activityItems.map((item) => {
                  const target = item.session_id
                    ? `/build/${item.session_id}`
                    : item.conversation_id
                      ? item.payload?.mode === "isla"
                        ? `/isla?thread=${item.conversation_id}`
                        : `/rag/${item.conversation_id}`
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
            )}
          </details>
        </aside>
      </div>
    </div>
  );
}
