import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  buildAPI,
  type BuildEvent,
  type BuildInteraction,
  type BuildSession,
} from "../api/build";
import {
  EmptyState,
  ErrorState,
  Loading,
  PageHeader,
  Panel,
  StatusBadge,
  TextArea,
} from "../components/ui";
import Markdown from "../components/Markdown";
import PluginStudio from "../components/build/PluginStudio";
import { LayersIcon, RefreshIcon, StopIcon, WarningIcon } from "../components/icons";
import { useCurrentUser } from "../hooks/useAuth";
import { useI18n } from "../i18n/context";


function statusLabelKey(status: string): "build.idle" | "build.running" | "build.waiting" | "build.failed" {
  if (status === "idle") return "build.idle";
  if (status === "running") return "build.running";
  if (status === "waiting") return "build.waiting";
  return "build.failed";
}

function statusTone(status: string): "neutral" | "accent" | "warning" | "danger" | "success" {
  switch (status) {
    case "running":
      return "accent";
    case "waiting":
      return "warning";
    case "failed":
      return "danger";
    case "idle":
      return "success";
    default:
      return "neutral";
  }
}

function eventText(event: BuildEvent): string {
  const data = event.data || {};
  if (typeof data.text === "string") return data.text;
  const message = data.message;
  if (message && typeof message === "object") {
    const content = (message as Record<string, unknown>).content;
    if (Array.isArray(content)) {
      return content
        .map((block) =>
          block && typeof block === "object" && typeof (block as Record<string, unknown>).text === "string"
            ? String((block as Record<string, unknown>).text)
            : "",
        )
        .join("");
    }
  }
  return "";
}

function errorOf(event: BuildEvent): string | null {
  if (event.type === "ametrine/error") {
    return typeof event.data.message === "string" ? event.data.message : "build failed";
  }
  if (event.type === "turn/end") {
    const reason = event.data.reason as Record<string, unknown> | undefined;
    if (reason && reason.kind === "error") {
      const error = reason.error as Record<string, unknown> | undefined;
      if (error && typeof error.message === "string") return error.message;
      return "turn failed";
    }
  }
  return null;
}

function interactionQuestionText(interaction: BuildInteraction): string {
  const raw = interaction.payload?.raw as Record<string, unknown> | undefined;
  const description = raw?.reason;
  if (typeof description === "string" && description.trim()) return description;
  return JSON.stringify(interaction.payload?.raw ?? interaction.payload, null, 2).slice(0, 800);
}

function InteractionCard({
  interaction,
  onRespond,
  busy,
}: {
  interaction: BuildInteraction;
  onRespond: (response: Record<string, unknown>) => void;
  busy: boolean;
}) {
  const { t } = useI18n();
  const [custom, setCustom] = useState<Record<string, string>>({});
  const [answers, setAnswers] = useState<Record<string, { selected: string[]; custom?: string }>>({});
  if (interaction.kind === "approval") {
    return (
      <div className="rounded-[--radius-md] border border-amber-300/60 bg-amber-50/70 px-3 py-2.5 dark:border-amber-500/30 dark:bg-amber-950/20">
        <div className="flex items-center gap-2">
          <WarningIcon className="h-4 w-4 text-amber-600 dark:text-amber-400" />
          <span className="text-[--text-sm] font-medium text-ink">{t("build.approvalTitle")}</span>
          <span className="text-[11px] text-ink-subtle">
            {String(interaction.payload?.toolName ?? "")}
          </span>
        </div>
        <p className="mt-1 whitespace-pre-wrap text-[11px] text-ink-muted">
          {interactionQuestionText(interaction)}
        </p>
        <p className="mt-1 text-[11px] text-ink-subtle">{t("build.approvalDesc")}</p>
        <div className="mt-2 flex flex-wrap gap-2">
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={busy}
            onClick={() => onRespond({ outcome: "allowed-once" })}
          >
            {t("build.allowOnce")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-ghost !py-1 text-[11px]"
            disabled={busy}
            onClick={() => onRespond({ outcome: "rejected" })}
          >
            {t("build.reject")}
          </button>
        </div>
      </div>
    );
  }
  const questions = Array.isArray(interaction.payload?.questions)
    ? (interaction.payload.questions as Record<string, unknown>[])
    : [];
  const answer = (question: Record<string, unknown>, selected: string[], customText?: string) => {
    const id = String(question.id ?? "");
    if (questions.length === 1) {
      onRespond({
        answers: [{ id, selected, ...(customText ? { custom: customText } : {}) }],
      });
      return;
    }
    setAnswers((prev) => ({ ...prev, [id]: { selected, ...(customText ? { custom: customText } : {}) } }));
  };
  const submitAll = () =>
    onRespond({
      answers: questions.map((question) => {
        const id = String(question.id ?? "");
        const value = answers[id] ?? { selected: [] };
        return { id, ...value };
      }),
    });
  return (
    <div className="rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
      <div className="text-[--text-sm] font-medium text-ink">{t("build.questionTitle")}</div>
      <div className="mt-2 space-y-2">
        {questions.map((question, index) => {
          const id = String(question.id ?? index);
          const options = Array.isArray(question.options)
            ? (question.options as Record<string, unknown>[])
            : [];
          return (
            <div key={id}>
              {typeof question.header === "string" && (
                <div className="text-[11px] font-medium text-ink-subtle">{question.header}</div>
              )}
              <p className="whitespace-pre-wrap text-[--text-sm] text-ink">
                {String(question.question ?? "")}
              </p>
              {options.length > 0 ? (
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {options.map((option) => {
                    const label = String(option.label ?? "");
                    return (
                      <button
                        key={label}
                        type="button"
                        className="a-btn a-btn-ghost !py-1 text-[11px]"
                        disabled={busy}
                        onClick={() => answer(question, [label])}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
              ) : (
                <div className="mt-1.5 flex gap-2">
                  <input
                    className="a-input min-w-0 flex-1"
                    placeholder={t("build.questionFallback")}
                    value={custom[id] ?? ""}
                    onChange={(event) => setCustom((prev) => ({ ...prev, [id]: event.target.value }))}
                  />
                  <button
                    type="button"
                    className="a-btn a-btn-primary !py-1 text-[11px]"
                    disabled={busy || !(custom[id] ?? "").trim()}
                    onClick={() => answer(question, [], (custom[id] ?? "").trim())}
                  >
                    {t("build.answer")}
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>
      {questions.length > 1 && (
        <div className="mt-2 flex justify-end">
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={busy || questions.some((question) => !answers[String(question.id ?? "")])}
            onClick={submitAll}
          >
            {t("build.answer")}
          </button>
        </div>
      )}
    </div>
  );
}

function SessionList({
  sessions,
  activeId,
  onCreate,
  creating,
}: {
  sessions: BuildSession[];
  activeId?: string;
  onCreate: (kind: "build" | "creator") => void;
  creating: boolean;
}) {
  const { t } = useI18n();
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 gap-1.5 border-b border-line-subtle p-2">
        <button
          type="button"
          className="a-btn a-btn-primary min-w-0 flex-1 !px-2 !py-1 text-[11px]"
          disabled={creating}
          onClick={() => onCreate("build")}
        >
          + {t("build.newSession")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-ghost min-w-0 flex-1 !px-2 !py-1 text-[11px]"
          disabled={creating}
          onClick={() => onCreate("creator")}
        >
          {t("build.creator")}
        </button>
      </div>
      <nav className="min-h-0 flex-1 overflow-y-auto p-1.5">
        {sessions.length === 0 ? (
          <p className="px-2 py-3 text-[11px] text-ink-subtle">{t("build.emptyTitle")}</p>
        ) : (
          <ul className="space-y-0.5">
            {sessions.map((session) => (
              <li key={session.id}>
                <Link
                  to={`/build/${session.id}`}
                  className={`block rounded-[--radius-sm] px-2 py-1.5 text-[11px] transition-colors ${
                    session.id === activeId
                      ? "bg-accent-soft text-accent-ink"
                      : "text-ink-muted hover:bg-surface-hover hover:text-ink"
                  }`}
                >
                  <span className="flex items-center gap-1.5">
                    <span className="truncate font-medium">{session.title || session.id.slice(0, 8)}</span>
                    <span className="ml-auto shrink-0 text-[10px] text-ink-subtle">{session.kind}</span>
                  </span>
                  {session.last_message && (
                    <span className="mt-0.5 block truncate text-[10px] text-ink-subtle">
                      {session.last_message}
                    </span>
                  )}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </nav>
    </div>
  );
}

export default function BuildPage() {
  const { t } = useI18n();
  const { sessionId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: user } = useCurrentUser();
  const [input, setInput] = useState("");
  const [respondingId, setRespondingId] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const isPlugins = location.pathname === "/build/plugins";

  const status = useQuery({
    queryKey: ["build", "status"],
    queryFn: buildAPI.status,
    refetchInterval: 30_000,
  });
  const sessions = useQuery({
    queryKey: ["build", "sessions"],
    queryFn: buildAPI.sessions,
    refetchInterval: 15_000,
  });
  const detail = useQuery({
    queryKey: ["build", "session", sessionId],
    queryFn: () => buildAPI.session(sessionId!),
    enabled: !!sessionId && !isPlugins,
    refetchInterval: (query) => {
      const value = query.state.data;
      return value && (value.session.status === "running" || value.session.status === "waiting")
        ? 1500
        : false;
    },
  });

  const create = useMutation({
    mutationFn: (kind: "build" | "creator") => buildAPI.createSession(kind),
    onSuccess: (session) => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      navigate(`/build/${session.id}`);
    },
  });

  const send = useMutation({
    mutationFn: (text: string) => buildAPI.send(sessionId!, text),
    onSuccess: () => {
      setInput("");
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
    },
  });

  const cancel = useMutation({
    mutationFn: () => buildAPI.cancel(sessionId!),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
    },
  });

  const respond = useMutation({
    mutationFn: ({ interaction, response }: { interaction: BuildInteraction; response: Record<string, unknown> }) =>
      buildAPI.respond(sessionId!, interaction.id, response),
    onMutate: ({ interaction }) => setRespondingId(interaction.id),
    onSettled: () => {
      setRespondingId(null);
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
    },
  });

  const bootstrap = useMutation({
    mutationFn: buildAPI.bootstrap,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["build", "status"] }),
  });

  useEffect(() => {
    if (!isPlugins && !sessionId && sessions.data?.length) {
      const first = sessions.data[0];
      if (first) navigate(`/build/${first.id}`, { replace: true });
    }
  }, [isPlugins, navigate, sessionId, sessions.data]);

  const events = useMemo(() => detail.data?.events ?? [], [detail.data]);
  const pending = (detail.data?.interactions ?? []).filter((item) => item.status === "pending");

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [events.length, pending.length]);

  const timeline = useMemo(() => {
    const items: { key: string; body: ReactNode }[] = [];
    for (const event of events) {
      if (event.type === "ametrine/prompt") {
        items.push({
          key: `e${event.seq}`,
          body: (
            <div key={event.seq} className="flex justify-end">
              <div className="max-w-[85%] whitespace-pre-wrap rounded-[--radius-md] bg-accent px-3 py-2 text-[--text-sm] text-accent-contrast">
                {eventText(event)}
              </div>
            </div>
          ),
        });
      } else if (event.type === "assistant/message") {
        const text = eventText(event);
        if (!text.trim()) continue;
        items.push({
          key: `e${event.seq}`,
          body: (
            <div key={event.seq} className="max-w-full rounded-[--radius-md] border border-line-subtle bg-surface px-3 py-2 text-[--text-sm]">
              <Markdown content={text} />
            </div>
          ),
        });
      } else if (event.type === "tool/call") {
        items.push({
          key: `e${event.seq}`,
          body: (
            <details key={event.seq} className="rounded-[--radius-sm] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px]">
              <summary className="cursor-pointer text-ink-muted">
                {t("build.toolCall")} · {String(event.data.name ?? "tool")}
              </summary>
              <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-all font-mono text-[10px] text-ink-subtle">
                {String(event.data.arguments ?? "")}
              </pre>
            </details>
          ),
        });
      } else if (event.type === "tool/result") {
        const text = eventText(event);
        if (!text.trim()) continue;
        items.push({
          key: `e${event.seq}`,
          body: (
            <details key={event.seq} className="rounded-[--radius-sm] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px]">
              <summary className="cursor-pointer text-ink-muted">{t("build.toolResult")}</summary>
              <pre className="mt-1 max-h-52 overflow-auto whitespace-pre-wrap break-all font-mono text-[10px] text-ink-subtle">
                {text.slice(0, 8000)}
              </pre>
            </details>
          ),
        });
      } else {
        const error = errorOf(event);
        if (error) {
          items.push({
            key: `e${event.seq}`,
            body: (
              <div key={event.seq} className="rounded-[--radius-sm] border border-red-300/60 bg-red-50/60 px-2.5 py-1.5 text-[11px] text-red-700 dark:border-red-500/30 dark:bg-red-950/20 dark:text-red-300">
                {error}
              </div>
            ),
          });
        }
      }
    }
    return items;
  }, [events, t]);

  if (isPlugins) {
    return <PluginStudio />;
  }

  const ready = status.data?.ready !== false;
  const activeSession = detail.data?.session;

  return (
    <div className="flex h-full flex-col">
      <div className="mx-auto w-full max-w-[86rem] px-4 pt-5 md:px-8">
        <PageHeader
          title={t("build.title")}
          description={t("build.desc")}
          actions={
            <div className="flex flex-wrap items-center gap-2">
              {user?.permissions?.includes("admin") && (
                <Link to="/build/plugins" className="a-btn a-btn-ghost">
                  {t("build.pluginsLink")}
                </Link>
              )}
              {status.data && (
                <StatusBadge tone={ready ? "success" : "warning"} dot>
                  {ready ? `${status.data.version}` : t("build.runtimeMissing")}
                </StatusBadge>
              )}
            </div>
          }
        />
      </div>

      {!ready && (
        <div className="mx-auto mb-3 w-full max-w-[86rem] px-4 md:px-8">
          <div className="flex flex-wrap items-center gap-3 rounded-[--radius-md] border border-amber-300/60 bg-amber-50/60 px-3 py-2 text-[11px] text-ink-muted dark:border-amber-500/30 dark:bg-amber-950/20">
            <WarningIcon className="h-4 w-4 text-amber-600 dark:text-amber-400" />
            <span className="min-w-0 flex-1">
              {status.data?.profile_error || t("build.runtimeMissing")}
              {status.data?.llm_bound === false ? " · llm 未绑定" : ""}
            </span>
            {user?.permissions?.includes("admin") && (
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={bootstrap.isPending}
                onClick={() => bootstrap.mutate()}
              >
                {t("build.bootstrap")}
              </button>
            )}
          </div>
        </div>
      )}

      <div className="mx-auto flex min-h-0 w-full max-w-[86rem] flex-1 gap-3 px-4 pb-4 md:px-8">
        <aside className="hidden w-56 shrink-0 overflow-hidden rounded-[--radius-md] border border-line-subtle bg-surface lg:block">
          <SessionList
            sessions={sessions.data ?? []}
            activeId={sessionId}
            onCreate={(kind) => create.mutate(kind)}
            creating={create.isPending}
          />
        </aside>

        <section className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-[--radius-md] border border-line-subtle bg-surface">
          {!sessionId ? (
            <EmptyState
              icon={LayersIcon}
              title={t("build.emptyTitle")}
              description={t("build.emptyDesc")}
              action={
                <button type="button" className="a-btn a-btn-primary" onClick={() => create.mutate("build")}>
                  {t("build.newSession")}
                </button>
              }
            />
          ) : detail.isLoading ? (
            <Loading />
          ) : detail.isError ? (
            <ErrorState error={detail.error} onRetry={() => detail.refetch()} />
          ) : (
            <>
              <header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line-subtle bg-surface-sunken px-3 py-2">
                <span className="truncate text-[--text-sm] font-medium text-ink">
                  {activeSession?.title}
                </span>
                {activeSession && (
                  <StatusBadge tone={statusTone(activeSession.status)} dot>
                    {t(statusLabelKey(activeSession.status))}
                  </StatusBadge>
                )}
                <span className="ml-auto flex items-center gap-1.5">
                  <button
                    type="button"
                    className="a-btn a-btn-ghost !px-1.5 !py-1"
                    title={t("build.events")}
                    onClick={() => detail.refetch()}
                  >
                    <RefreshIcon className="h-3.5 w-3.5" />
                  </button>
                  {(activeSession?.status === "running" || activeSession?.status === "waiting") && (
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-2 !py-1 text-[11px]"
                      disabled={cancel.isPending}
                      onClick={() => cancel.mutate()}
                    >
                      <StopIcon className="mr-1 h-3 w-3" />
                      {t("build.cancel")}
                    </button>
                  )}
                </span>
              </header>

              <div className="min-h-0 flex-1 space-y-2 overflow-y-auto px-3 py-3">
                {timeline.length === 0 && pending.length === 0 ? (
                  <p className="py-8 text-center text-[11px] text-ink-subtle">{t("build.noEvents")}</p>
                ) : (
                  timeline.map((item) => item.body)
                )}
                {pending.map((interaction) => (
                  <InteractionCard
                    key={interaction.id}
                    interaction={interaction}
                    busy={respondingId === interaction.id}
                    onRespond={(response) => respond.mutate({ interaction, response })}
                  />
                ))}
                <div ref={bottomRef} />
              </div>

              <div className="border-t border-line-subtle p-2.5">
                {send.isError && (
                  <p className="mb-1.5 text-[11px] text-danger">
                    {(send.error as Error).message}
                  </p>
                )}
                <TextArea
                  value={input}
                  onChange={(event) => setInput(event.target.value)}
                  placeholder={t("build.composerPlaceholder")}
                  rows={2}
                  className="resize-none"
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && !event.shiftKey && input.trim() && !send.isPending) {
                      event.preventDefault();
                      send.mutate(input.trim());
                    }
                  }}
                />
                <div className="mt-1.5 flex justify-end">
                  <button
                    type="button"
                    className="a-btn a-btn-primary"
                    disabled={!input.trim() || send.isPending || activeSession?.status === "running"}
                    onClick={() => send.mutate(input.trim())}
                  >
                    {t("build.send")}
                  </button>
                </div>
              </div>
            </>
          )}
        </section>

        <aside className="hidden w-72 shrink-0 flex-col gap-2 overflow-y-auto xl:flex">
          <Panel title={t("build.artifacts")} bodyClass="max-h-72 overflow-y-auto">
            {(detail.data?.artifacts ?? []).length === 0 ? (
              <p className="px-3 py-3 text-[11px] text-ink-subtle">{t("build.noArtifacts")}</p>
            ) : (
              <ul className="divide-y divide-line-subtle">
                {detail.data?.artifacts.map((artifact) => (
                  <li key={artifact.id} className="px-3 py-2">
                    <div className="truncate text-[11px] font-medium text-ink">{artifact.path}</div>
                    <div className="mt-0.5 text-[10px] text-ink-subtle">
                      {artifact.kind} · {Math.max(1, Math.round(artifact.size / 1024))} KB
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
          <Panel title={t("build.runs")} bodyClass="max-h-60 overflow-y-auto">
            {(detail.data?.runs ?? []).length === 0 ? (
              <p className="px-3 py-3 text-[11px] text-ink-subtle">—</p>
            ) : (
              <ul className="divide-y divide-line-subtle">
                {detail.data?.runs.map((run) => (
                  <li key={run.id} className="px-3 py-2 text-[11px]">
                    <div className="flex items-center gap-2">
                      <StatusBadge tone={run.status === "done" ? "success" : run.status === "running" ? "accent" : "danger"}>
                        {run.status}
                      </StatusBadge>
                      <span className="text-[10px] text-ink-subtle">
                        {run.started_at ? new Date(run.started_at).toLocaleString() : ""}
                      </span>
                    </div>
                    {run.error && <p className="mt-1 text-[10px] text-danger">{run.error}</p>}
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </aside>
      </div>
    </div>
  );
}
