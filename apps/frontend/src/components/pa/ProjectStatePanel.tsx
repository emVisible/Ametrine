import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  paAPI,
  type PaBriefPreview,
  type PaProjectDetail,
  type PaProjectLog,
  type PaProjectStateEntry,
} from "../../api/pa";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import { ErrorNotice } from "../chat";
import { CloseIcon, RefreshIcon, SparkIcon } from "../icons";
import { buildProjectEntryPayload, type ProjectEntryKind } from "../../utils/pa";

const ENTRY_KINDS: { kind: ProjectEntryKind; key: MsgKey }[] = [
  { kind: "note", key: "pa.projectKindNote" },
  { kind: "decision", key: "pa.projectKindDecision" },
  { kind: "constraint", key: "pa.projectKindConstraint" },
  { kind: "open_loop", key: "pa.projectKindOpenLoop" },
  { kind: "next_step", key: "pa.projectKindNextStep" },
];

function EntryList({
  titleKey,
  items,
  onPromote,
  onNewTask,
  busy,
}: {
  titleKey: MsgKey;
  items: PaProjectStateEntry[];
  onPromote?: (logId: number) => void;
  onNewTask?: (text: string) => void;
  busy?: boolean;
}) {
  const { t } = useI18n();
  if (!items.length) return null;
  return (
    <div>
      <h4 className="text-[11px] font-medium text-ink-muted">{t(titleKey)}</h4>
      <ul className="mt-1 space-y-1">
        {items.map((item) => (
          <li
            key={item.log_id}
            className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px] leading-relaxed text-ink"
          >
            <div className="flex items-start gap-2">
              <span className="min-w-0 flex-1">{item.text}</span>
              {onNewTask && (
                <button
                  type="button"
                  className="a-btn a-btn-outline shrink-0 !px-1.5 !py-0.5 text-[10px]"
                  disabled={busy}
                  onClick={() => onNewTask(item.text)}
                >
                  {t("pa.projectNewTask")}
                </button>
              )}
              {onPromote && (
                <button
                  type="button"
                  className="a-btn a-btn-ghost shrink-0 !px-1.5 !py-0.5 text-[10px]"
                  disabled={busy}
                  onClick={() => onPromote(item.log_id)}
                >
                  {t("pa.projectPromoteMemory")}
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

export interface ProjectStatePanelViewProps {
  workspaceId: string;
  detail?: PaProjectDetail | null;
  loading?: boolean;
  error?: string | null;
  busy?: boolean;
  notice?: string | null;
  onRetry?: () => void;
  onClose: () => void;
  onAddEntry: (kind: ProjectEntryKind, text: string) => Promise<void> | void;
  onConfirm: (logId: number) => Promise<void> | void;
  onReject: (logId: number) => Promise<void> | void;
  onSync: () => Promise<void> | void;
  onSetPrimary: (sessionId: string) => Promise<void> | void;
  onRebuild?: () => Promise<void> | void;
  onPromote?: (logId: number) => Promise<void> | void;
  onReview?: () => Promise<void> | void;
  onNewTask?: (text: string) => void;
  briefPreview?: PaBriefPreview | null;
  onToggleBrief?: (enabled: boolean) => Promise<void> | void;
}

export function ProjectStatePanelView({
  workspaceId,
  detail,
  loading = false,
  error = null,
  busy = false,
  notice = null,
  onRetry,
  onClose,
  onAddEntry,
  onConfirm,
  onReject,
  onSync,
  onSetPrimary,
  onRebuild,
  onPromote,
  onReview,
  onNewTask,
  briefPreview,
  onToggleBrief,
}: ProjectStatePanelViewProps) {
  const { t } = useI18n();
  const [kind, setKind] = useState<ProjectEntryKind>("note");
  const [text, setText] = useState("");
  const [submittingEntry, setSubmittingEntry] = useState(false);
  const state = detail?.state?.state;
  const candidates = detail?.candidates ?? [];
  const primarySessionId =
    detail?.primary_session?.id || detail?.project?.primary_session_id || null;
  const sessions = useMemo(() => detail?.sessions ?? [], [detail]);
  const sync = detail?.sync;
  const reviews = detail?.reviews ?? [];
  const submitEntry = async () => {
    const payload = buildProjectEntryPayload(kind, text);
    if (!payload) return;
    setSubmittingEntry(true);
    try {
      await onAddEntry(payload.kind, payload.text);
      setText("");
    } finally {
      setSubmittingEntry(false);
    }
  };
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/30" role="dialog" aria-modal="true">
      <button
        type="button"
        aria-label={t("pa.projectPanelClose")}
        className="min-w-0 flex-1 cursor-default"
        onClick={onClose}
      />
      <aside
        className="flex h-full w-full max-w-xl flex-col overflow-hidden border-l border-line bg-surface shadow-pop"
        data-testid="project-state-panel"
      >
        <header className="flex items-start gap-3 border-b border-line-subtle px-4 py-3">
          <div className="min-w-0 flex-1">
            <p className="text-[10px] font-medium uppercase tracking-wide text-ink-subtle">
              {t("pa.projectPanelTitle")}
            </p>
            <h2 className="mt-0.5 truncate text-[--text-sm] font-semibold text-ink">
              {detail?.project?.name || t("pa.projectPanelTitle")}
            </h2>
            {detail?.project?.root_path && (
              <p className="mt-0.5 truncate font-mono text-[10px] text-ink-subtle">
                {detail.project.root_path}
              </p>
            )}
            {state && (
              <p className="mt-0.5 text-[10px] text-ink-subtle">
                {t("pa.projectRevision", { rev: detail?.state?.revision ?? 0 })}
                {detail?.state?.updated_at
                  ? ` · ${new Date(detail.state.updated_at).toLocaleString()}`
                  : ""}
              </p>
            )}
          </div>
          <Link
            to={`/dashboard/workbench?project_id=${encodeURIComponent(workspaceId)}`}
            className="a-btn a-btn-outline shrink-0 !py-1 text-[11px]"
          >
            {t("pa.projectOpenWorkbench")}
          </Link>
          <Link
            to={`/amy?project_id=${encodeURIComponent(workspaceId)}`}
            className="a-btn a-btn-outline shrink-0 !py-1 text-[11px]"
          >
            <SparkIcon className="h-3 w-3" />
            {t("pa.projectAskAmy")}
          </Link>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("pa.projectPanelClose")}
            className="rounded-[--radius-sm] p-1 text-ink-subtle transition-ui hover:bg-surface-hover hover:text-ink"
          >
            <CloseIcon className="h-4 w-4" />
          </button>
        </header>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-3">
          {error && <ErrorNotice message={error} onRetry={onRetry} />}
          {loading && !detail && (
            <p className="text-[11px] text-ink-subtle">{t("pa.projectLoading")}</p>
          )}
          {notice && (
            <p className="rounded-[--radius-md] border border-accent-border/60 bg-accent-soft px-2.5 py-1.5 text-[11px] text-accent-ink">
              {notice}
            </p>
          )}

          {detail && state && (
            <>
              {sync && (
                <p
                  className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px] text-ink-muted"
                  data-testid="project-sync-summary"
                >
                  {sync.pending_jobs + sync.running_jobs > 0
                    ? t("pa.projectSyncPending", {
                        n: sync.pending_jobs + sync.running_jobs,
                      })
                    : t("pa.projectSynced")}
                  {sync.last_synced_at
                    ? ` · ${t("pa.projectLastSynced", {
                        time: new Date(sync.last_synced_at).toLocaleString(),
                      })}`
                    : ""}
                </p>
              )}
              {(briefPreview || onToggleBrief) && (
                <section className="space-y-1.5 rounded-[--radius-lg] border border-line-subtle bg-surface p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-[12px] font-semibold text-ink">
                      {t("pa.projectBriefTitle")}
                    </h3>
                    <span className="text-[10px] text-ink-subtle">
                      {t("pa.projectBriefRevision", {
                        rev: briefPreview?.revision ?? detail.state.revision ?? 0,
                      })}
                    </span>
                    {onToggleBrief && (
                      <button
                        type="button"
                        className="a-btn a-btn-outline ms-auto !py-0.5 text-[10px]"
                        disabled={busy}
                        onClick={() =>
                          void onToggleBrief(!(briefPreview?.enabled ?? true))
                        }
                      >
                        {briefPreview?.enabled === false
                          ? t("pa.projectBriefEnable")
                          : t("pa.projectBriefDisable")}
                      </button>
                    )}
                  </div>
                  <p className="text-[10px] leading-relaxed text-ink-subtle">
                    {t("pa.projectBriefHint")}
                  </p>
                  <details className="text-[11px] text-ink-muted">
                    <summary className="cursor-pointer select-none hover:text-ink">
                      {t("pa.projectBriefPreview")}
                    </summary>
                    <pre className="mt-1.5 max-h-48 overflow-auto whitespace-pre-wrap rounded-[--radius-md] bg-surface-sunken px-2.5 py-2 font-mono text-[10px] leading-relaxed">
                      {briefPreview?.text || t("pa.projectBriefEmpty")}
                    </pre>
                  </details>
                </section>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-[11px] text-ink-muted">
                  {t("pa.projectConfirmedCounts", {
                    decisions: state.decisions.length,
                    constraints: state.constraints.length,
                    loops: state.open_loops.length,
                  })}
                </p>
                <button
                  type="button"
                  className="a-btn a-btn-outline ms-auto !py-1 text-[11px]"
                  disabled={busy}
                  onClick={() => void onSync()}
                >
                  <RefreshIcon className="h-3 w-3" />
                  {t("pa.projectSync")}
                </button>
                {onRebuild && (
                  <button
                    type="button"
                    className="a-btn a-btn-ghost !py-1 text-[11px]"
                    disabled={busy}
                    onClick={() => void onRebuild()}
                  >
                    {t("pa.projectRebuild")}
                  </button>
                )}
                {onReview && (
                  <button
                    type="button"
                    className="a-btn a-btn-outline !py-1 text-[11px]"
                    disabled={busy}
                    onClick={() => void onReview()}
                  >
                    {t("pa.projectReviewButton")}
                  </button>
                )}
              </div>
              {state.last_review && (
                <div
                  className="rounded-[--radius-md] border border-accent-border/50 bg-accent-soft/40 px-2.5 py-2 text-[11px] leading-relaxed text-ink"
                  data-testid="project-last-review"
                >
                  <p className="text-[10px] font-medium text-ink-muted">
                    {t("pa.projectReviewTitle")}
                  </p>
                  <p className="mt-0.5">{state.last_review.summary}</p>
                </div>
              )}
              {reviews.length > 0 && (
                <section className="space-y-1.5">
                  <h3 className="text-[12px] font-semibold text-ink">
                    {t("pa.projectReviewsTitle")}
                  </h3>
                  <ul className="space-y-1">
                    {reviews.slice(0, 5).map((item) => (
                      <li
                        key={item.id}
                        className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px] text-ink-muted"
                      >
                        {item.summary}
                        {item.created_at && (
                          <span className="ms-2 text-[10px] text-ink-subtle">
                            {new Date(item.created_at).toLocaleString()}
                          </span>
                        )}
                      </li>
                    ))}
                  </ul>
                </section>
              )}

              <section className="space-y-2.5 rounded-[--radius-lg] border border-line-subtle bg-surface p-3">
                <div>
                  <h3 className="text-[12px] font-semibold text-ink">
                    {t("pa.projectStateTitle")}
                  </h3>
                  <p className="mt-0.5 text-[10px] leading-relaxed text-ink-subtle">
                    {t("pa.projectStateHint")}
                  </p>
                </div>
                {(state.focus || state.brief) && (
                  <div className="rounded-[--radius-md] bg-surface-sunken px-2.5 py-1.5 text-[11px] leading-relaxed text-ink">
                    {state.focus && <p className="font-medium">{state.focus}</p>}
                    {state.brief && <p className="text-ink-muted">{state.brief}</p>}
                  </div>
                )}
                <EntryList titleKey="pa.projectDecisions" items={state.decisions} onPromote={onPromote ? (id) => void onPromote(id) : undefined} onNewTask={onNewTask} busy={busy} />
                <EntryList titleKey="pa.projectConstraints" items={state.constraints} onPromote={onPromote ? (id) => void onPromote(id) : undefined} onNewTask={onNewTask} busy={busy} />
                <EntryList titleKey="pa.projectOpenLoops" items={state.open_loops} onPromote={onPromote ? (id) => void onPromote(id) : undefined} onNewTask={onNewTask} busy={busy} />
                <EntryList titleKey="pa.projectNextSteps" items={state.next_steps} onPromote={onPromote ? (id) => void onPromote(id) : undefined} onNewTask={onNewTask} busy={busy} />
                <EntryList titleKey="pa.projectNotes" items={state.notes ?? []} onPromote={onPromote ? (id) => void onPromote(id) : undefined} onNewTask={onNewTask} busy={busy} />
                {!state.focus &&
                  !state.brief &&
                  !state.decisions.length &&
                  !state.constraints.length &&
                  !state.open_loops.length &&
                  !state.next_steps.length &&
                  !(state.notes ?? []).length && (
                    <p className="text-[11px] text-ink-subtle">{t("pa.projectStateEmpty")}</p>
                  )}

                <div className="space-y-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken/70 p-2.5">
                  <p className="text-[11px] font-medium text-ink-muted">
                    {t("pa.projectAddEntryTitle")}
                  </p>
                  <div className="flex gap-2">
                    <select
                      aria-label={t("pa.projectEntryKind")}
                      className="a-input !h-8 !w-auto !py-0 text-[11px]"
                      value={kind}
                      disabled={busy || submittingEntry}
                      onChange={(event) => setKind(event.target.value as ProjectEntryKind)}
                    >
                      {ENTRY_KINDS.map((item) => (
                        <option key={item.kind} value={item.kind}>
                          {t(item.key)}
                        </option>
                      ))}
                    </select>
                    <input
                      aria-label={t("pa.projectEntryText")}
                      className="a-input !h-8 min-w-0 flex-1 !py-0 text-[11px]"
                      value={text}
                      maxLength={4000}
                      placeholder={t("pa.projectEntryPlaceholder")}
                      disabled={busy || submittingEntry}
                      onChange={(event) => setText(event.target.value)}
                    />
                    <button
                      type="button"
                      className="a-btn a-btn-primary !py-1 text-[11px]"
                      disabled={busy || submittingEntry || !text.trim()}
                      onClick={() => void submitEntry()}
                    >
                      {t("pa.projectAddEntry")}
                    </button>
                  </div>
                </div>
              </section>

              <section className="space-y-2 rounded-[--radius-lg] border border-warning-border/60 bg-surface p-3">
                <div className="flex items-center gap-2">
                  <h3 className="text-[12px] font-semibold text-ink">
                    {t("pa.projectCandidatesTitle")}
                  </h3>
                  <span className="rounded-full bg-warning-soft px-1.5 py-0.5 text-[10px] font-medium text-warning tnum">
                    {candidates.length}
                  </span>
                </div>
                <p className="text-[10px] leading-relaxed text-ink-subtle">
                  {t("pa.projectCandidatesHint")}
                </p>
                {candidates.length === 0 ? (
                  <p className="text-[11px] text-ink-subtle">{t("pa.projectCandidatesEmpty")}</p>
                ) : (
                  <ul className="space-y-2">
                    {candidates.map((item: PaProjectLog) => (
                      <li
                        key={item.id}
                        className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2"
                      >
                        <p className="text-[11px] leading-relaxed text-ink">{item.summary}</p>
                        <div className="mt-1.5 flex items-center gap-2">
                          <span className="text-[10px] text-ink-subtle">
                            {item.kind} · {item.actor}
                          </span>
                          <button
                            type="button"
                            className="a-btn a-btn-primary ms-auto !py-0.5 text-[10px]"
                            disabled={busy}
                            onClick={() => void onConfirm(item.id)}
                          >
                            {t("pa.projectConfirm")}
                          </button>
                          <button
                            type="button"
                            className="a-btn a-btn-ghost !py-0.5 text-[10px]"
                            disabled={busy}
                            onClick={() => void onReject(item.id)}
                          >
                            {t("pa.projectReject")}
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="space-y-2">
                <h3 className="text-[12px] font-semibold text-ink">
                  {t("pa.projectSessionsTitle")}
                </h3>
                {sessions.length === 0 ? (
                  <p className="text-[11px] text-ink-subtle">{t("pa.projectNoSessions")}</p>
                ) : (
                  <ul className="space-y-1.5">
                    {sessions.map((session) => {
                      const isPrimary = primarySessionId === session.id;
                      return (
                        <li
                          key={session.id}
                          className="rounded-[--radius-md] border border-line-subtle bg-surface px-2.5 py-2"
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <Link
                              to={`/build/${session.id}`}
                              className="min-w-0 flex-1 truncate text-[11px] font-medium text-ink hover:text-accent-ink hover:underline"
                            >
                              {session.title || session.id}
                            </Link>
                            {isPrimary && (
                              <span className="rounded-full bg-accent-soft px-1.5 py-0.5 text-[10px] text-accent-ink">
                                {t("pa.projectPrimarySession")}
                              </span>
                            )}
                            {!isPrimary && session.kind !== "creator" && !session.archived && (
                              <button
                                type="button"
                                className="a-btn a-btn-outline !py-0.5 text-[10px]"
                                disabled={busy}
                                onClick={() => void onSetPrimary(session.id)}
                              >
                                {t("pa.projectSetPrimary")}
                              </button>
                            )}
                          </div>
                          {session.latest_checkpoint && (
                            <p className="mt-1 text-[10px] leading-relaxed text-ink-muted">
                              {t("pa.projectCheckpointPrefix")}: {session.latest_checkpoint.summary}
                            </p>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              <section className="space-y-2">
                <h3 className="text-[12px] font-semibold text-ink">
                  {t("pa.projectTasksTitle")}
                </h3>
                {detail.tasks.length === 0 ? (
                  <p className="text-[11px] text-ink-subtle">{t("pa.projectTasksEmpty")}</p>
                ) : (
                  <ul className="space-y-1">
                    {detail.tasks.slice(0, 8).map((task) => (
                      <li
                        key={task.id}
                        className="flex items-center gap-2 rounded-[--radius-md] border border-line-subtle bg-surface px-2.5 py-1.5 text-[11px]"
                      >
                        <span className="min-w-0 flex-1 truncate font-medium text-ink">
                          {task.title}
                        </span>
                        <span className="text-[10px] text-ink-subtle">{task.stage}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="space-y-2">
                <h3 className="text-[12px] font-semibold text-ink">
                  {t("pa.projectCheckpointsTitle")}
                </h3>
                {detail.checkpoints.length === 0 ? (
                  <p className="text-[11px] text-ink-subtle">{t("pa.projectCheckpointsEmpty")}</p>
                ) : (
                  <ul className="space-y-1.5">
                    {detail.checkpoints.slice(0, 6).map((cp) => (
                      <li
                        key={cp.id}
                        className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px] text-ink-muted"
                      >
                        {cp.summary}
                        {cp.created_at && (
                          <span className="ms-2 text-[10px] text-ink-subtle">
                            {new Date(cp.created_at).toLocaleString()}
                          </span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </>
          )}
        </div>
      </aside>
    </div>
  );
}

export function ProjectStatePanel({
  workspaceId,
  onClose,
  onNewTask,
}: {
  workspaceId: string;
  onClose: () => void;
  onNewTask?: (text: string) => void;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const detail = useQuery({
    queryKey: ["pa", "project", workspaceId],
    queryFn: () => paAPI.getProject(workspaceId),
    enabled: !!workspaceId,
  });
  const briefPreview = useQuery({
    queryKey: ["pa", "project", "brief", workspaceId],
    queryFn: () => paAPI.briefPreview(workspaceId),
    enabled: !!workspaceId,
  });
  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["pa", "project", workspaceId] });
    queryClient.invalidateQueries({ queryKey: ["pa", "project", "brief", workspaceId] });
    queryClient.invalidateQueries({ queryKey: ["pa", "projects"] });
  };
  const addEntry = useMutation({
    mutationFn: ({ kind, text }: { kind: ProjectEntryKind; text: string }) =>
      paAPI.addProjectEntry(workspaceId, { kind, text }),
    onSuccess: invalidate,
  });
  const confirm = useMutation({
    mutationFn: (logId: number) => paAPI.confirmProjectLog(workspaceId, logId),
    onSuccess: invalidate,
  });
  const reject = useMutation({
    mutationFn: (logId: number) => paAPI.rejectProjectLog(workspaceId, logId),
    onSuccess: invalidate,
  });
  const sync = useMutation({
    mutationFn: () => paAPI.syncProject(workspaceId),
    onSuccess: invalidate,
  });
  const primary = useMutation({
    mutationFn: (sessionId: string) => paAPI.setPrimarySession(workspaceId, sessionId),
    onSuccess: invalidate,
  });
  const rebuild = useMutation({
    mutationFn: () => paAPI.rebuildProject(workspaceId),
    onSuccess: invalidate,
  });
  const promote = useMutation({
    mutationFn: (logId: number) => paAPI.promoteProjectLog(workspaceId, logId),
    onSuccess: () => {
      invalidate();
      queryClient.invalidateQueries({ queryKey: ["personal", "memory"] });
    },
  });
  const review = useMutation({
    mutationFn: () => paAPI.reviewProject(workspaceId),
    onSuccess: invalidate,
  });
  const briefSettings = useMutation({
    mutationFn: (enabled: boolean) => paAPI.setBriefSettings(workspaceId, enabled),
    onSuccess: invalidate,
  });
  const error =
    detail.error?.message ||
    addEntry.error?.message ||
    confirm.error?.message ||
    reject.error?.message ||
    sync.error?.message ||
    primary.error?.message ||
    rebuild.error?.message ||
    promote.error?.message ||
    review.error?.message ||
    briefSettings.error?.message ||
    briefPreview.error?.message ||
    null;
  const notice = promote.isSuccess
    ? t("pa.projectPromoted")
    : review.isSuccess
      ? t("pa.projectReviewDone")
      : sync.data
        ? t("pa.projectSyncQueued", { n: sync.data.queued.length })
        : null;
  const busy =
    addEntry.isPending ||
    confirm.isPending ||
    reject.isPending ||
    sync.isPending ||
    primary.isPending ||
    rebuild.isPending ||
    promote.isPending ||
    review.isPending ||
    briefSettings.isPending;
  return (
    <ProjectStatePanelView
      workspaceId={workspaceId}
      detail={detail.data}
      loading={detail.isLoading}
      error={error}
      busy={busy}
      notice={notice}
      onRetry={() => void detail.refetch()}
      onClose={onClose}
      onAddEntry={async (kind, text) => {
        await addEntry.mutateAsync({ kind, text });
      }}
      onConfirm={async (logId) => {
        await confirm.mutateAsync(logId);
      }}
      onReject={async (logId) => {
        await reject.mutateAsync(logId);
      }}
      onSync={async () => {
        await sync.mutateAsync();
      }}
      onSetPrimary={async (sessionId) => {
        await primary.mutateAsync(sessionId);
      }}
      onRebuild={async () => {
        await rebuild.mutateAsync();
      }}
      onPromote={async (logId) => {
        await promote.mutateAsync(logId);
      }}
      onReview={async () => {
        await review.mutateAsync();
      }}
      briefPreview={briefPreview.data ?? null}
      onToggleBrief={async (enabled) => {
        await briefSettings.mutateAsync(enabled);
      }}
      onNewTask={onNewTask}
    />
  );
}
