import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { buildAPI, type BuildArtifact } from "../../api/build";
import { paAPI, type PaAttentionRespond, type PaTask } from "../../api/pa";
import type { AmySourceRef } from "../../api/amy";
import { useI18n } from "../../i18n/context";
import { AttentionCard } from "../pa/AttentionCard";
import { TaskCard } from "../pa/TaskCard";
import { ErrorNotice } from "../chat";
import { ArtifactFinderButton } from "../build/ArtifactFinderButton";
import { taskDrawerPhase } from "../../utils/amy";

function useTaskControl(taskId: string) {
  const queryClient = useQueryClient();
  const { t } = useI18n();
  const [error, setError] = useState<string | null>(null);
  const control = useMutation({
    mutationFn: (args: {
      action: "start" | "continue" | "retry" | "stop" | "done";
      meta?: Record<string, unknown>;
    }) => paAPI.controlTask(taskId, { action: args.action, meta: args.meta }),
    onSuccess: () => {
      setError(null);
      queryClient.invalidateQueries({ queryKey: ["pa", "task", taskId] });
      queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
    },
    onError: (err: Error) => setError(t("amy.taskFailed", { msg: err.message })),
  });
  return { control, error };
}

export function InlineTaskCard({
  taskId,
  onOpen,
}: {
  taskId: string;
  onOpen: (taskId: string) => void;
}) {
  const { t } = useI18n();
  const taskQuery = useQuery({
    queryKey: ["pa", "task", taskId],
    queryFn: () => paAPI.getTask(taskId),
    refetchInterval: (query) => {
      const task = query.state.data as PaTask | undefined;
      return task && ["done", "cancelled", "failed", "interrupted", "review_ready"].includes(task.stage)
        ? false
        : 2500;
    },
  });
  const { control } = useTaskControl(taskId);
  if (taskQuery.isError) {
    return <ErrorNotice message={(taskQuery.error as Error).message} onRetry={() => void taskQuery.refetch()} />;
  }
  const task = taskQuery.data;
  if (!task) {
    return <p className="mt-2 text-[11px] text-ink-subtle">{t("common.loading")}</p>;
  }
  return (
    <div className="mt-2 space-y-2">
      <TaskCard
        task={task}
        busy={control.isPending}
        onControl={(action, meta) => control.mutate({ action, meta })}
      />
      <div className="flex flex-wrap items-center gap-2">
        {task.build_session_id ? (
          <Link
            to={`/build/${task.build_session_id}${
              task.workspace_id ? `?workspace=${encodeURIComponent(task.workspace_id)}` : ""
            }`}
            className="a-btn a-btn-primary !py-1 text-[11px]"
          >
            {t("quickDispatch.openBuild")}
          </Link>
        ) : (
          <span className="text-[11px] text-ink-subtle">{t("quickDispatch.noSession")}</span>
        )}
        <button
          type="button"
          onClick={() => onOpen(taskId)}
          className="a-btn a-btn-outline !py-1 text-[11px]"
        >
          {t("amy.thread.executionOpen")}
        </button>
      </div>
    </div>
  );
}

function ArtifactImportRow({
  sessionId,
  artifact,
  sources,
}: {
  sessionId: string;
  artifact: BuildArtifact;
  sources: AmySourceRef[];
}) {
  const { t } = useI18n();
  const [sourceKey, setSourceKey] = useState("");
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const selected = useMemo(
    () => sources.find((item) => `${item.database_name}/${item.collection_name}` === sourceKey),
    [sourceKey, sources],
  );
  if (done) {
    return <p className="text-[11px] text-success">{t("amy.thread.executionImportDone")}</p>;
  }
  const importNow = async () => {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      await buildAPI.importArtifact(sessionId, artifact.id, {
        database_name: selected.database_name,
        collection_name: selected.collection_name,
        confirm: true,
      });
      setDone(true);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="mt-1.5 space-y-1.5">
      {sources.length === 0 ? (
        <p className="text-[10px] text-ink-subtle">{t("amy.thread.executionSelectSource")}</p>
      ) : (
        <>
          <select
            value={sourceKey}
            onChange={(event) => setSourceKey(event.target.value)}
            className="w-full rounded-[--radius-sm] border border-line-subtle bg-surface px-2 py-1 text-[11px] text-ink-muted"
          >
            <option value="">{t("amy.thread.executionSelectSource")}</option>
            {sources.map((item) => {
              const key = `${item.database_name}/${item.collection_name}`;
              return (
                <option key={key} value={key}>
                  {key}
                </option>
              );
            })}
          </select>
          <button
            type="button"
            disabled={!selected || busy}
            onClick={() => void importNow()}
            className="a-btn a-btn-primary !py-1 text-[11px]"
          >
            {busy ? t("common.loading") : t("amy.thread.executionImportKb")}
          </button>
        </>
      )}
      {error && <p className="text-[11px] text-danger">{error}</p>}
    </div>
  );
}

export function TaskExecutionDrawer({
  taskId,
  sources,
  onClose,
}: {
  taskId: string;
  sources: AmySourceRef[];
  onClose: () => void;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [showAllEvents, setShowAllEvents] = useState(false);
  const taskQuery = useQuery({
    queryKey: ["pa", "task", taskId],
    queryFn: () => paAPI.getTask(taskId),
    refetchInterval: 3000,
  });
  const task = taskQuery.data;
  const phase = taskDrawerPhase({
    isLoading: taskQuery.isLoading,
    isError: taskQuery.isError,
    hasTask: Boolean(task),
  });
  const sessionId = task?.build_session_id || null;
  const buildQuery = useQuery({
    queryKey: ["amy", "build-session", sessionId],
    queryFn: () => buildAPI.session(sessionId!),
    enabled: !!sessionId,
    refetchInterval: 3000,
  });
  const { control } = useTaskControl(taskId);
  const respond = useMutation({
    mutationFn: ({ id, body }: { id: string; body: PaAttentionRespond }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["pa", "task", taskId] });
      queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
    },
  });
  const detail = buildQuery.data;
  const events = detail?.events ?? [];
  const visibleEvents = showAllEvents ? events.slice(-30) : events.slice(-8);
  const artifacts = detail?.artifacts ?? [];
  const interactions = detail?.interactions ?? [];

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/30" role="dialog" aria-modal="true">
      <button
        type="button"
        aria-label={t("amy.thread.executionClose")}
        className="min-w-0 flex-1 cursor-default"
        onClick={onClose}
      />
      <aside className="flex h-full w-full max-w-2xl flex-col overflow-hidden border-l border-line bg-surface shadow-pop">
        <header className="flex items-center gap-2 border-b border-line-subtle px-4 py-3">
          <div className="min-w-0 flex-1">
            <p className="text-[10px] font-medium uppercase tracking-wide text-ink-subtle">
              {t("amy.thread.executionTitle")}
            </p>
            <h2 className="mt-0.5 truncate text-[--text-sm] font-semibold text-ink">
              {task?.title || taskId.slice(0, 8)}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="a-btn a-btn-outline shrink-0 !py-1 text-[11px]"
          >
            {t("amy.thread.executionClose")}
          </button>
        </header>
        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-3">
          {phase === "loading" ? (
            <p className="text-[11px] text-ink-subtle">{t("amy.thread.executionLoading")}</p>
          ) : phase === "error" ? (
            <ErrorNotice message={(taskQuery.error as Error).message} />
          ) : phase === "ready" && task ? (
            <>
              <TaskCard
                task={task}
                busy={control.isPending}
                onControl={(action, meta) => control.mutate({ action, meta })}
              />
              {task.pending_attention && (
                <section>
                  <h3 className="mb-1.5 text-[11px] font-medium text-ink-muted">
                    {t("amy.thread.executionApprovals")}
                  </h3>
                  <AttentionCard
                    attention={task.pending_attention}
                    busy={respond.isPending}
                    onRespond={(body) =>
                      respond.mutate({ id: task.pending_attention!.id, body })
                    }
                  />
                </section>
              )}
              {!sessionId ? (
                <p className="text-[11px] text-ink-subtle">{t("amy.thread.executionNoSession")}</p>
              ) : (
                <>
                  <div className="flex flex-wrap items-center gap-2">
                    <Link to={`/build/${sessionId}`} className="a-btn a-btn-outline !py-1 text-[11px]">
                      {t("amy.thread.executionOpenBuild")}
                    </Link>
                    {buildQuery.isFetching && (
                      <span className="text-[10px] text-ink-subtle">{t("common.loading")}</span>
                    )}
                  </div>
                  <section>
                    <h3 className="mb-1.5 text-[11px] font-medium text-ink-muted">
                      {t("amy.thread.executionSteps")}
                    </h3>
                    {visibleEvents.length === 0 ? (
                      <p className="text-[11px] text-ink-subtle">{t("amy.thread.executionNoEvents")}</p>
                    ) : (
                      <ol className="space-y-1.5">
                        {visibleEvents.map((event) => (
                          <li
                            key={`${event.seq}-${event.type}`}
                            className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px] text-ink-muted"
                          >
                            <span className="font-mono text-[10px] text-ink-subtle">{event.type}</span>
                            {typeof event.data?.summary === "string" && event.data.summary
                              ? ` · ${event.data.summary}`
                              : typeof event.data?.message === "string" && event.data.message
                                ? ` · ${event.data.message}`
                                : ""}
                          </li>
                        ))}
                      </ol>
                    )}
                    {events.length > visibleEvents.length && (
                      <button
                        type="button"
                        onClick={() => setShowAllEvents((value) => !value)}
                        className="mt-1.5 text-[10px] text-ink-subtle hover:text-accent-ink hover:underline"
                      >
                        {t("amy.thread.executionMoreEvents", { n: events.length })}
                      </button>
                    )}
                  </section>
                  {interactions.length > 0 && (
                    <section>
                      <h3 className="mb-1.5 text-[11px] font-medium text-ink-muted">
                        {t("amy.thread.executionApprovals")}
                      </h3>
                      <ul className="space-y-1 text-[11px] text-ink-muted">
                        {interactions.map((item) => (
                          <li key={item.id} className="rounded-[--radius-md] border border-line-subtle px-2.5 py-1.5">
                            <span className="font-mono text-[10px]">{item.kind}</span> · {item.status}
                            {typeof item.payload?.human_action === "string" && ` · ${item.payload.human_action}`}
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                  <section>
                    <h3 className="mb-1.5 text-[11px] font-medium text-ink-muted">
                      {t("amy.thread.executionArtifacts")}
                    </h3>
                    {artifacts.length === 0 ? (
                      <p className="text-[11px] text-ink-subtle">{t("amy.thread.executionNoArtifacts")}</p>
                    ) : (
                      <ul className="space-y-2">
                        {artifacts.map((artifact) => (
                          <li
                            key={artifact.id}
                            className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <p className="truncate text-[11px] font-medium text-ink">
                                  {artifact.title || artifact.path}
                                </p>
                                <p className="mt-0.5 truncate text-[10px] text-ink-subtle">
                                  {artifact.kind} · {artifact.path}
                                </p>
                              </div>
                              <ArtifactFinderButton
                                sessionId={sessionId}
                                artifact={artifact}
                              />
                            </div>
                            <ArtifactImportRow
                              sessionId={sessionId}
                              artifact={artifact}
                              sources={sources}
                            />
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                  {task.evidence && task.evidence.length > 0 && (
                    <section>
                      <h3 className="mb-1.5 text-[11px] font-medium text-ink-muted">
                        {t("amy.thread.executionEvidence")}
                      </h3>
                      <ul className="space-y-1 text-[11px] text-ink-muted">
                        {task.evidence.map((item) => (
                          <li key={item.id} className="rounded-[--radius-md] border border-line-subtle px-2.5 py-1.5">
                            <span className="font-mono text-[10px]">{item.kind}</span>
                            {item.summary ? ` · ${item.summary}` : ""}
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                </>
              )}
            </>
          ) : null}
        </div>
      </aside>
    </div>
  );
}
