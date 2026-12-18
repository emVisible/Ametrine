import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { buildAPI, type BuildWorkspace } from "../../api/build";
import { conversationAPI, type StoredMessage } from "../../api/converstion";
import {
  getIslaScope,
  recordIslaMetric,
  streamIslaTurn,
  type IslaCitation,
  type IslaEvent,
  type IslaIntent,
  type IslaMemoryContext,
  type IslaScope,
  type IslaSourceRef,
  type IslaTaskProposal,
  type IslaTurnMeta,
} from "../../api/isla";
import { paAPI, type PaTaskSpec } from "../../api/pa";
import { documentAPI } from "../../api/rag";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import Markdown from "../Markdown";
import { Composer, ErrorNotice } from "../chat";
import { TaskSpecCard } from "../pa/TaskSpecCard";
import { InlineTaskCard, TaskExecutionDrawer } from "./IslaTaskExecution";
import {
  BookIcon,
  CheckIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  CloseIcon,
  EditIcon,
  FileIcon,
  LayersIcon,
  PlusIcon,
  QuoteIcon,
  SparkIcon,
  WarningIcon,
} from "../icons";

export interface ThreadMessage {
  key: string;
  serverId?: string;
  role: "user" | "assistant";
  content: string;
  streaming?: boolean;
  turn?: IslaTurnMeta;
}

type ScopeChoice = { mode: "auto" | "explicit" | "off"; sources: IslaSourceRef[] };

const INTENT_LABEL: Record<string, MsgKey> = {
  answer: "isla.thread.intentAnswer",
  research: "isla.thread.intentResearch",
  task: "isla.thread.intentTask",
  memory: "isla.thread.intentMemory",
};

const STARTERS: { key: "qa" | "task" | "memory"; labelKey: MsgKey }[] = [
  { key: "qa", labelKey: "isla.thread.starterQa" },
  { key: "task", labelKey: "isla.thread.starterTask" },
  { key: "memory", labelKey: "isla.thread.starterMemory" },
];
const STARTER_ICONS = { qa: BookIcon, task: LayersIcon, memory: EditIcon } as const;
const MESSAGE_ACTION_CLASS =
  "text-[11px] text-ink-subtle underline-offset-2 transition-ui hover:text-accent-ink hover:underline";

function pairKey(source: IslaSourceRef) {
  return `${source.database_name}/${source.collection_name}`;
}

function mapStoredMessage(message: StoredMessage): ThreadMessage | null {
  const turn = (message.meta?.turn && typeof message.meta.turn === "object"
    ? (message.meta.turn as IslaTurnMeta)
    : undefined) || undefined;
  if (message.role === "user") {
    return {
      key: message.id || `user-${message.created_at || ""}`,
      serverId: message.id,
      role: "user",
      content: message.content || "",
    };
  }
  if (!message.content && !turn) return null;
  return {
    key: message.id || `assistant-${message.created_at || ""}`,
    serverId: message.id,
    role: "assistant",
    content: message.content || "",
    turn,
  };
}

function evidenceNoticeKey(turn: IslaTurnMeta): MsgKey | null {
  if (turn.evidence_status === "none" || turn.evidence_status === "insufficient") {
    return "isla.thread.evidenceNone";
  }
  if (turn.evidence_status === "degraded") return "isla.thread.evidenceDegraded";
  if (turn.evidence_reason === "direct") return "isla.thread.evidenceDirect";
  if (turn.evidence_reason === "no_kb") return "isla.thread.evidenceNoKb";
  return null;
}

function MemoryContextBlock({ items }: { items: IslaMemoryContext[] }) {
  const { t } = useI18n();
  if (!items.length) return null;
  return (
    <div className="mt-2 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken px-3 py-2">
      <p className="text-[10px] font-medium text-ink-muted">
        {t("isla.thread.memoryContextTitle")}
        <span className="ml-1.5 font-normal text-ink-subtle">
          {t("isla.thread.memoryContextProvided")}
        </span>
      </p>
      <ul className="mt-1.5 space-y-1">
        {items.map((item, index) => (
          <li key={item.id || index} className="text-[11px] leading-relaxed text-ink-muted">
            <span className="font-mono text-[10px] text-ink-subtle">{item.id}</span>
            {item.excerpt ? ` · ${item.excerpt}` : ""}
          </li>
        ))}
      </ul>
      <Link to="/isla?tab=memory" className="mt-1 inline-block text-[10px] text-accent-ink hover:underline">
        {t("isla.viewInMemory")}
      </Link>
    </div>
  );
}

function TraceDetails({ trace }: { trace?: Record<string, unknown> | null }) {
  const { t } = useI18n();
  if (!trace) return null;
  const queries = Array.isArray(trace.queries) ? trace.queries.map(String) : [];
  const rounds = Number(trace.rounds ?? 0);
  const candidates = Number(trace.candidates ?? 0);
  const degraded = typeof trace.degraded === "string" ? trace.degraded : null;
  const elapsed = Number(trace.elapsed_ms ?? 0);
  return (
    <details className="mt-2 text-[11px] text-ink-subtle">
      <summary className="cursor-pointer select-none hover:text-ink-muted">
        {t("isla.thread.traceTitle")}
        <span className="ml-2 tnum">
          {t("isla.thread.traceRounds", { n: rounds })} · {t("isla.thread.traceCandidates", { n: candidates })}
          {elapsed > 0 ? ` · ${t("isla.thread.traceElapsed", { ms: elapsed })}` : ""}
        </span>
      </summary>
      <div className="mt-1.5 space-y-1 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2">
        {queries.length > 0 && <p className="break-all">查询：{queries.join(" / ")}</p>}
        {degraded && (
          <p className="text-warning">{t("isla.thread.traceDegraded", { reason: degraded })}</p>
        )}
      </div>
    </details>
  );
}

function SourceDrawer({
  citation,
  onClose,
}: {
  citation: IslaCitation;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const documentId = citation.document_id;
  const chunksQuery = useQuery({
    queryKey: ["isla", "source", documentId],
    queryFn: () => documentAPI.getChunks(documentId!),
    enabled: !!documentId && citation.available !== false,
  });
  const chunks = chunksQuery.data ?? [];
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/30" role="dialog" aria-modal="true">
      <button
        type="button"
        aria-label={t("isla.thread.sourceClose")}
        className="min-w-0 flex-1 cursor-default"
        onClick={onClose}
      />
      <aside className="flex h-full w-full max-w-xl flex-col overflow-hidden border-l border-line bg-surface shadow-pop">
        <header className="flex items-start gap-3 border-b border-line-subtle px-4 py-3">
          <div className="min-w-0 flex-1">
            <p className="text-[10px] font-medium uppercase tracking-wide text-ink-subtle">
              {t("isla.thread.sourceTitle")}
            </p>
            <h2 className="mt-0.5 break-words text-[--text-sm] font-semibold text-ink">
              {citation.title || t("isla.thread.sourceUnavailable")}
            </h2>
            <p className="mt-0.5 text-[11px] text-ink-subtle">
              {[citation.database_name, citation.collection_name].filter(Boolean).join(" / ")}
              {citation.chunk_id != null
                ? ` · ${t("isla.thread.sourceChunk", { id: citation.chunk_id })}`
                : ""}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="a-btn a-btn-outline shrink-0 !py-1 text-[11px]"
          >
            {t("isla.thread.sourceClose")}
          </button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
          {citation.snippet && (
            <blockquote className="mb-3 whitespace-pre-wrap rounded-[--radius-lg] border-l-2 border-accent bg-surface-sunken px-3 py-2 text-[--text-sm] leading-relaxed text-ink">
              {citation.snippet}
            </blockquote>
          )}
          {!documentId ? (
            citation.snippet ? (
              <p className="text-[11px] text-ink-subtle">{t("isla.thread.memoryContextProvided")}</p>
            ) : (
              <p className="text-[11px] text-ink-subtle">{t("isla.thread.sourceUnavailable")}</p>
            )
          ) : citation.available === false ? (
            <p className="text-[11px] text-ink-subtle">{t("isla.thread.sourceUnavailable")}</p>
          ) : chunksQuery.isLoading ? (
            <p className="text-[11px] text-ink-subtle">{t("isla.thread.sourceLoading")}</p>
          ) : chunksQuery.isError ? (
            <ErrorNotice message={(chunksQuery.error as Error).message} />
          ) : chunks.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("isla.thread.sourceUnavailable")}</p>
          ) : (
            <div className="space-y-2">
              {chunks.map((chunk) => {
                const active = chunk.id === citation.chunk_id;
                return (
                  <article
                    key={chunk.id}
                    className={`rounded-[--radius-md] border px-3 py-2 text-[--text-sm] leading-relaxed ${
                      active
                        ? "border-accent-border bg-accent-soft text-ink"
                        : "border-line-subtle bg-surface text-ink-muted"
                    }`}
                  >
                    <p className="mb-1 flex items-center gap-2 text-[10px] text-ink-subtle">
                      <FileIcon className="h-3 w-3" />
                      {t("isla.thread.sourceChunk", { id: chunk.id })}
                      {active && <span className="text-accent-ink">· {t("isla.thread.sourceOpen")}</span>}
                    </p>
                    <p className="whitespace-pre-wrap">{chunk.content}</p>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}

function CitationSection({
  citations,
  onOpen,
}: {
  citations: IslaCitation[];
  onOpen: (citation: IslaCitation) => void;
}) {
  const { t } = useI18n();
  if (!citations.length) return null;
  const cited = citations.filter((item) => item.usage === "cited").length;
  return (
    <section className="mt-3.5 rounded-[--radius-xl] border border-line-subtle bg-surface-sunken/60 px-2.5 py-3">
      <header className="flex items-center gap-2 px-1.5 text-[11px] text-ink-subtle">
        <QuoteIcon className="h-3.5 w-3.5" />
        <span className="font-medium text-ink-muted">{t("isla.thread.sourceTitle")}</span>
        <span className="ml-auto text-[10px] font-normal tnum">
          {citations.length}
          {cited > 0 ? ` · ${t("isla.thread.sourceUsed")} ${cited}` : ""}
        </span>
      </header>
      <ol className="mt-1.5 space-y-0.5">
        {citations.map((citation) => {
          const status =
            citation.usage === "cited"
              ? t("isla.thread.sourceUsed")
              : citation.usage === "unavailable" || citation.available === false
                ? t("isla.thread.sourceUnavailable")
                : t("isla.thread.sourceRetrieved");
          const locator = citation.chunk_id != null
            ? t("isla.thread.sourceChunk", { id: citation.chunk_id })
            : citation.source_type === "memory"
              ? t("isla.thread.memoryContextTitle")
              : t("isla.thread.sourceNoLocator");
          return (
            <li key={`${citation.index}-${citation.document_id || citation.title}`}>
              <button
                type="button"
                onClick={() => onOpen(citation)}
                disabled={citation.available === false || (!citation.document_id && !citation.snippet)}
                className="group flex w-full items-start gap-2.5 rounded-[--radius-lg] px-1.5 py-1.5 text-left transition-ui hover:bg-surface disabled:cursor-not-allowed disabled:opacity-70 disabled:hover:bg-transparent"
              >
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-line bg-surface text-[10px] font-medium text-ink-muted tnum transition-ui group-hover:border-accent-border group-hover:text-accent-ink">
                  {citation.index}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[12px] font-medium text-ink">
                    {citation.title || t("isla.thread.sourceUnavailable")}
                  </span>
                  {citation.snippet && (
                    <span className="mt-0.5 line-clamp-2 block text-[11px] leading-relaxed text-ink-muted">
                      {citation.snippet}
                    </span>
                  )}
                  <span className="mt-1 block truncate text-[10px] text-ink-subtle">
                    {[
                      status,
                      citation.database_name,
                      locator,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </span>
                <ChevronRightIcon className="mt-1 h-3.5 w-3.5 shrink-0 text-ink-subtle opacity-0 transition-ui group-hover:opacity-100" />
              </button>
            </li>
          );
        })}
      </ol>
      {cited === 0 && citations.some((item) => item.available !== false) && (
        <p className="mt-1.5 px-1.5 text-[10px] text-ink-subtle">
          {t("isla.thread.noCitationDetected")}
        </p>
      )}
    </section>
  );
}

function MemoryProposalCard({
  proposal,
  conversationId,
  turnId,
  onConfirmed,
}: {
  proposal: { text: string; why?: string };
  conversationId?: string;
  turnId?: string;
  onConfirmed: () => void;
}) {
  const { t } = useI18n();
  const [state, setState] = useState<"pending" | "saved" | "cancelled">("pending");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (state === "saved") {
    return (
      <div className="mt-2 rounded-[--radius-lg] border border-accent-border bg-accent-soft px-3 py-2 text-[11px] text-accent-ink">
        {t("isla.memorySaved")}
        <Link to="/isla?tab=memory" className="ml-2 underline">
          {t("isla.viewInMemory")}
        </Link>
      </div>
    );
  }
  if (state === "cancelled") {
    return <p className="mt-2 text-[11px] text-ink-subtle">{t("isla.cancel")}</p>;
  }
  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await paAPI.writeMemory({ text: proposal.text, why: proposal.why, confirm: true });
      recordIslaMetric("memory_confirmed", { conversation_id: conversationId, turn_id: turnId });
      setState("saved");
      onConfirmed();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="mt-3 overflow-hidden rounded-[--radius-xl] border border-accent-border/70 bg-surface shadow-card">
      <header className="flex items-center gap-2 border-b border-line-subtle bg-accent-soft/35 px-4 py-3">
        <EditIcon className="h-4 w-4 text-accent" />
        <h3 className="text-[13px] font-semibold text-ink">
          {t("isla.thread.memoryProposalTitle")}
        </h3>
      </header>
      <div className="px-4 py-3.5">
        <p className="text-[11px] leading-relaxed text-ink-subtle">{t("isla.memoryConfirmDesc")}</p>
        <blockquote className="mt-2.5 whitespace-pre-wrap rounded-[--radius-lg] border-l-2 border-accent bg-surface-sunken px-3 py-2 text-[12px] leading-relaxed text-ink">
          {proposal.text}
        </blockquote>
        {error && <p className="mt-2 text-[11px] text-danger">{error}</p>}
        <div className="mt-3.5 flex items-center justify-end gap-2 border-t border-line-subtle pt-3">
          <button
            type="button"
            className="a-btn a-btn-ghost !px-3 !py-1.5 text-[12px]"
            disabled={busy}
            onClick={() => setState("cancelled")}
          >
            {t("isla.cancel")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-primary !px-3.5 !py-1.5 text-[12px]"
            disabled={busy}
            onClick={() => void confirm()}
          >
            {busy ? t("isla.memorySaving") : t("isla.memoryConfirm")}
          </button>
        </div>
      </div>
    </section>
  );
}

function TaskProposalCard({
  proposal,
  projects,
  linkedTaskId,
  conversationId,
  turnId,
  onDispatched,
  onOpenExecution,
}: {
  proposal: IslaTaskProposal;
  projects: BuildWorkspace[];
  linkedTaskId?: string;
  conversationId?: string;
  turnId?: string;
  onDispatched: () => void;
  onOpenExecution: (taskId: string) => void;
}) {
  const { t } = useI18n();
  const [state, setState] = useState<"pending" | "cancelled" | "dispatched">(
    linkedTaskId ? "dispatched" : "pending",
  );
  const [taskId, setTaskId] = useState<string | null>(linkedTaskId || null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mergedProjects = useMemo(() => {
    const byId = new Map<string, BuildWorkspace>();
    for (const item of projects) byId.set(item.id, item);
    if (!byId.has(proposal.project.id)) {
      byId.set(proposal.project.id, {
        id: proposal.project.id,
        name: proposal.project.name,
        path: proposal.project.root_path || "",
        root_path: proposal.project.root_path || "",
        slug: "",
        status: "active",
        capabilities: (proposal.project.capabilities || {}) as unknown as BuildWorkspace["capabilities"],
        created_at: "",
        updated_at: "",
      });
    }
    return Array.from(byId.values());
  }, [projects, proposal.project]);
  if (state === "dispatched") {
    if (taskId) {
      return (
        <div className="mt-2 space-y-1">
          <p className="text-[11px] text-success">{t("isla.taskDispatched")}</p>
          <InlineTaskCard taskId={taskId} onOpen={onOpenExecution} />
        </div>
      );
    }
    return (
      <div className="mt-2 rounded-[--radius-lg] border border-accent-border bg-accent-soft px-3 py-2 text-[11px] text-accent-ink">
        {t("isla.taskDispatched")}
        <Link to="/isla?tab=workbench" className="ml-2 underline">
          {t("isla.thread.taskOpenWorkbench")}
        </Link>
      </div>
    );
  }
  if (state === "cancelled") {
    return <p className="mt-2 text-[11px] text-ink-subtle">{t("isla.cancel")}</p>;
  }
  const confirm = async (spec: PaTaskSpec) => {
    setBusy(true);
    setError(null);
    try {
      const task = await paAPI.createTask(spec);
      setTaskId(task.id);
      recordIslaMetric("task_confirmed", {
        conversation_id: conversationId,
        turn_id: turnId,
        task_id: task.id,
      });
      setState("dispatched");
      onDispatched();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="mt-3">
      <TaskSpecCard
        spec={proposal.spec as unknown as PaTaskSpec}
        projects={mergedProjects}
        busy={busy}
        onCancel={() => {
          recordIslaMetric("task_cancelled", { conversation_id: conversationId, turn_id: turnId });
          setState("cancelled");
        }}
        onConfirm={(spec) => void confirm(spec)}
      />
      {error && <ErrorNotice message={error} />}
    </div>
  );
}

function ScopePanel({
  available,
  draft,
  setDraft,
  excluded,
  onApply,
  onApplyRetry,
  onClose,
  canRetry,
}: {
  available: IslaSourceRef[];
  draft: ScopeChoice;
  setDraft: (next: ScopeChoice) => void;
  excluded: IslaScope["excluded"];
  onApply: () => void;
  onApplyRetry: () => void;
  onClose: () => void;
  canRetry: boolean;
}) {
  const { t } = useI18n();
  const grouped = useMemo(() => {
    const map = new Map<string, IslaSourceRef[]>();
    for (const item of available) {
      const list = map.get(item.database_name) || [];
      list.push(item);
      map.set(item.database_name, list);
    }
    return Array.from(map.entries());
  }, [available]);
  const selectedKeys = new Set(draft.sources.map(pairKey));
  const toggle = (source: IslaSourceRef) => {
    const key = pairKey(source);
    const nextSources = selectedKeys.has(key)
      ? draft.sources.filter((item) => pairKey(item) !== key)
      : [...draft.sources, source];
    setDraft({ mode: "explicit", sources: nextSources });
  };
  const choiceClass = (active: boolean) =>
    `inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-[11px] transition-ui ${
      active
        ? "border-accent-border bg-accent-soft text-accent-ink"
        : "border-line-subtle bg-surface text-ink-muted hover:border-line-strong hover:text-ink"
    }`;
  const emptyExplicit = draft.mode === "explicit" && draft.sources.length === 0;
  return (
    <section className="mb-2 rounded-[--radius-xl] border border-line bg-surface p-4 text-[11px] shadow-pop">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-[13px] font-semibold text-ink">{t("isla.thread.scopePanelTitle")}</h3>
          <p className="mt-0.5 leading-relaxed text-ink-subtle">{t("isla.thread.scopeAutoHint")}</p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label={t("isla.thread.scopeCancel")}
          title={t("isla.thread.scopeCancel")}
          className="rounded-[--radius-sm] p-1 text-ink-subtle transition-ui hover:bg-surface-hover hover:text-ink"
        >
          <CloseIcon className="h-3.5 w-3.5" />
        </button>
      </div>
      {available.length === 0 && (
        <p className="mt-2 text-ink-subtle">{t("isla.thread.scopeNoKb")}</p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          aria-pressed={draft.mode === "auto"}
          className={choiceClass(draft.mode === "auto")}
          onClick={() => setDraft({ mode: "auto", sources: [] })}
        >
          {draft.mode === "auto" && <CheckIcon className="h-3 w-3" />}
          {t("isla.thread.scopeAuto", { n: available.length })}
        </button>
        <button
          type="button"
          aria-pressed={draft.mode === "off"}
          className={choiceClass(draft.mode === "off")}
          onClick={() => setDraft({ mode: "off", sources: [] })}
        >
          {draft.mode === "off" && <CheckIcon className="h-3 w-3" />}
          {t("isla.thread.scopeOff")}
        </button>
      </div>
      {available.length > 0 && (
        <div className="mt-3 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/70 px-3 py-2.5">
          <p className="text-[10px] font-medium tracking-wide text-ink-subtle">
            {draft.mode === "explicit" && draft.sources.length > 0
              ? t("isla.thread.scopeExplicit", { n: draft.sources.length })
              : t("isla.thread.scopeSourcesLabel")}
          </p>
          <div className="mt-2 max-h-44 space-y-2 overflow-y-auto overscroll-contain pr-1">
            {grouped.map(([db, collections]) => (
              <div key={db}>
                <p className="text-[10px] text-ink-subtle">{db}</p>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {collections.map((source) => {
                    const key = pairKey(source);
                    const selected = selectedKeys.has(key);
                    return (
                      <button
                        key={key}
                        type="button"
                        aria-pressed={selected}
                        onClick={() => toggle(source)}
                        className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[11px] transition-ui ${
                          selected
                            ? "border-accent-border bg-accent-soft text-accent-ink"
                            : "border-line bg-surface text-ink-muted hover:border-line-strong hover:text-ink"
                        }`}
                      >
                        {selected && <CheckIcon className="h-3 w-3" />}
                        {source.collection_name}
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      {excluded.length > 0 && (
        <p className="mt-2.5 leading-relaxed text-warning">
          {t("isla.thread.scopeExcluded", { n: excluded.length })}:{" "}
          {excluded.map((item) => `${item.database_name}/${item.collection_name}`).join("、")}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
        <button
          type="button"
          className="a-btn a-btn-outline !py-1 text-[11px]"
          disabled={emptyExplicit}
          onClick={onApply}
        >
          {t("isla.thread.scopeApply")}
        </button>
        {canRetry && (
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={emptyExplicit}
            onClick={onApplyRetry}
          >
            {t("isla.thread.scopeRetry")}
          </button>
        )}
      </div>
    </section>
  );
}

export function IslaThread() {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const threadParam = searchParams.get("thread");
  const threadsQuery = useQuery({
    queryKey: ["isla", "threads"],
    queryFn: () => conversationAPI.list(),
  });
  const islaThreads = useMemo(
    () => (threadsQuery.data ?? []).filter((item) => item.mode === "isla"),
    [threadsQuery.data],
  );
  const scopeQuery = useQuery({
    queryKey: ["isla", "scope"],
    queryFn: getIslaScope,
    staleTime: 30_000,
  });
  const workspacesQuery = useQuery({
    queryKey: ["build", "workspaces"],
    queryFn: buildAPI.workspaces,
    staleTime: 30_000,
  });
  const activeThreadId = useMemo(() => {
    if (threadParam === "new") return null;
    if (threadParam) return threadParam;
    return islaThreads[0]?.id ?? null;
  }, [threadParam, islaThreads]);

  const messagesQuery = useQuery({
    queryKey: ["isla", "messages", activeThreadId],
    queryFn: () => conversationAPI.getMessages(activeThreadId!),
    enabled: !!activeThreadId,
  });
  const threadKey = activeThreadId ?? "new";
  const storedMessages = useMemo(() => {
    if (!activeThreadId || !messagesQuery.data) return [];
    return messagesQuery.data
      .map(mapStoredMessage)
      .filter((item): item is ThreadMessage => item !== null);
  }, [activeThreadId, messagesQuery.data]);
  // 本地流式状态按线程 key 隔离；切换线程时自然回落到服务器消息，不需要 effect 里 setState。
  const [localState, setLocalState] = useState<{ threadKey: string; messages: ThreadMessage[] } | null>(null);
  const [localConversationId, setLocalConversationId] = useState<string | null>(null);
  const messages = localState?.threadKey === threadKey ? localState.messages : storedMessages;
  const conversationId =
    activeThreadId ?? (threadParam === "new" ? null : localConversationId);
  const conversationIdRef = useRef<string | null>(activeThreadId);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [intentChoice, setIntentChoice] = useState<"auto" | IslaIntent>("auto");
  const [scopeChoice, setScopeChoice] = useState<ScopeChoice>({ mode: "auto", sources: [] });
  const [scopeDraft, setScopeDraft] = useState<ScopeChoice>({ mode: "auto", sources: [] });
  const [scopeOpen, setScopeOpen] = useState(false);
  const [activeCitation, setActiveCitation] = useState<IslaCitation | null>(null);
  const [executionTaskId, setExecutionTaskId] = useState<string | null>(null);
  const [lastScope, setLastScope] = useState<IslaScope | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [messages.length, sending, scopeOpen]);

  const mutateMessages = useCallback(
    (updater: (prev: ThreadMessage[]) => ThreadMessage[]) => {
      setLocalState((prev) => {
        const base = prev && prev.threadKey === threadKey ? prev.messages : storedMessages;
        return { threadKey, messages: updater(base) };
      });
    },
    [storedMessages, threadKey],
  );

  const patchAssistant = useCallback(
    (update: (message: ThreadMessage) => ThreadMessage) => {
      mutateMessages((prev) => {
        const index = prev.length - 1;
        const current = index >= 0 ? prev[index] : undefined;
        if (!current || current.role !== "assistant") return prev;
        const next = prev.slice();
        next[index] = update(current);
        return next;
      });
    },
    [mutateMessages],
  );

  const updateThreadParam = useCallback(
    (id: string) => {
      const next = new URLSearchParams(searchParams);
      next.set("thread", id);
      next.delete("tab");
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const send = useCallback(
    async (rawText: string, overrideIntent?: IslaIntent, overrideScope?: ScopeChoice) => {
      const text = rawText.trim();
      if (!text || sending) return;
      const now = Date.now();
      const userKey = `local-user-${now}`;
      const assistantKey = `local-assistant-${now}`;
      const chosenScope = overrideScope ?? scopeChoice;
      const scopePayload =
        chosenScope.mode === "auto"
          ? undefined
          : { mode: chosenScope.mode, sources: chosenScope.mode === "explicit" ? chosenScope.sources : [] };
      conversationIdRef.current = conversationId || null;
      mutateMessages((prev) => [
        ...prev,
        { key: userKey, role: "user", content: text },
        {
          key: assistantKey,
          role: "assistant",
          content: "",
          streaming: true,
          turn: {
            intent: overrideIntent || "answer",
            intent_source: overrideIntent ? "override" : "auto",
            status: "streaming",
          },
        },
      ]);
      setInput("");
      setError(null);
      setSending(true);
      const controller = new AbortController();
      abortRef.current = controller;
      await streamIslaTurn(
        {
          message: text,
          conversation_id: conversationId || undefined,
          intent: overrideIntent,
          scope: scopePayload,
        },
        (event: IslaEvent) => {
          switch (event.type) {
            case "turn_started": {
              const cid = typeof event.conversation_id === "string" ? event.conversation_id : "";
              if (cid) {
                conversationIdRef.current = cid;
                setLocalConversationId(cid);
              }
              patchAssistant((message) => ({
                ...message,
                turn: {
                  ...(message.turn || {}),
                  turn_id: typeof event.turn_id === "string" ? event.turn_id : undefined,
                  intent: event.intent as IslaIntent,
                  intent_source: typeof event.intent_source === "string" ? event.intent_source : "auto",
                  status: "streaming",
                },
              }));
              break;
            }
            case "token":
              patchAssistant((message) => ({
                ...message,
                content: message.content + String(event.content || ""),
              }));
              break;
            case "scope": {
              const scope: IslaScope = {
                mode: String(event.mode || "auto"),
                has_kb: Boolean(event.has_kb),
                sources: (event.sources as IslaSourceRef[]) || [],
                available: (event.available as IslaSourceRef[]) || [],
                excluded:
                  (event.excluded as IslaScope["excluded"]) || [],
                reason: typeof event.reason === "string" ? event.reason : null,
              };
              setLastScope(scope);
              patchAssistant((message) => ({
                ...message,
                turn: { ...(message.turn || {}), scope },
              }));
              break;
            }
            case "memory_context":
              patchAssistant((message) => ({
                ...message,
                turn: {
                  ...(message.turn || {}),
                  memory_context: (event.items as IslaMemoryContext[]) || [],
                  memory_event_ids: (event.event_ids as string[]) || [],
                },
              }));
              break;
            case "citation":
              patchAssistant((message) => ({
                ...message,
                turn: {
                  ...(message.turn || {}),
                  citations: Array.isArray(event.data) ? (event.data as IslaCitation[]) : [],
                },
              }));
              break;
            case "evidence":
              patchAssistant((message) => ({
                ...message,
                turn: {
                  ...(message.turn || {}),
                  evidence_status: typeof event.status === "string" ? event.status : undefined,
                  evidence_reason: typeof event.reason === "string" ? event.reason : null,
                },
              }));
              break;
            case "trace_summary": {
              const { type: _type, ...trace } = event;
              patchAssistant((message) => ({
                ...message,
                turn: { ...(message.turn || {}), retrieval_trace_summary: trace },
              }));
              break;
            }
            case "memory_proposal":
              patchAssistant((message) => ({
                ...message,
                turn: {
                  ...(message.turn || {}),
                  kind: "memory_proposal",
                  status: "done",
                  memory_proposal: {
                    text: String(event.text || ""),
                    why: typeof event.why === "string" ? event.why : undefined,
                  },
                },
              }));
              break;
            case "task_proposal":
              patchAssistant((message) => ({
                ...message,
                turn: {
                  ...(message.turn || {}),
                  kind: "task_proposal",
                  status: "done",
                  task_proposal: {
                    spec: (event.spec as Record<string, unknown>) || {},
                    project: (event.project as IslaTaskProposal["project"]) || {
                      id: "",
                      name: "",
                    },
                  },
                },
              }));
              break;
            case "error":
              setError(String(event.message || "Request failed"));
              patchAssistant((message) => ({
                ...message,
                streaming: false,
                turn: {
                  ...(message.turn || {}),
                  status: "failed",
                  error: {
                    code: typeof event.code === "string" ? event.code : undefined,
                    message: typeof event.message === "string" ? event.message : undefined,
                  },
                },
              }));
              break;
            case "done":
              patchAssistant((message) => ({ ...message, streaming: false }));
              break;
            default:
              break;
          }
        },
        (streamError) => {
          setError(streamError.message);
          patchAssistant((message) => ({
            ...message,
            streaming: false,
            turn: {
              ...(message.turn || {}),
              status: "failed",
              error: { code: "stream_failed", message: streamError.message },
            },
          }));
        },
        controller.signal,
      );
      abortRef.current = null;
      setSending(false);
      patchAssistant((message) => ({ ...message, streaming: false }));
      const finalConversationId = conversationIdRef.current;
      queryClient.invalidateQueries({ queryKey: ["isla", "threads"] });
      if (finalConversationId) {
        queryClient.invalidateQueries({ queryKey: ["isla", "messages", finalConversationId] });
        if (finalConversationId !== activeThreadId) updateThreadParam(finalConversationId);
      }
    },
    [
      activeThreadId,
      conversationId,
      mutateMessages,
      patchAssistant,
      queryClient,
      scopeChoice,
      sending,
      updateThreadParam,
    ],
  );

  const available = scopeQuery.data?.available ?? lastScope?.available ?? [];
  const excluded = lastScope?.excluded ?? [];
  const lastUserMessage = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const message = messages[i];
      if (message?.role === "user") return message.content;
    }
    return null;
  }, [messages]);
  const scopeLabel = useMemo(() => {
    if (scopeChoice.mode === "off") return t("isla.thread.scopeOff");
    if (scopeChoice.mode === "explicit") {
      return t("isla.thread.scopeExplicit", { n: scopeChoice.sources.length });
    }
    return t("isla.thread.scopeAuto", { n: available.length });
  }, [available.length, scopeChoice, t]);

  const openScope = () => {
    setScopeDraft(scopeChoice);
    setScopeOpen((value) => !value);
  };
  const startNewThread = () => {
    const next = new URLSearchParams(searchParams);
    next.set("thread", "new");
    next.delete("tab");
    setSearchParams(next, { replace: true });
    setLocalConversationId(null);
    setLocalState(null);
    setError(null);
  };

  const submit = () => {
    if (!input.trim() || sending) return;
    void send(input, intentChoice === "auto" ? undefined : intentChoice);
  };

  const activeTitle =
    islaThreads.find((item) => item.id === activeThreadId)?.title?.trim() ||
    t("isla.thread.title");

  return (
    <section
      className="flex h-[calc(100dvh-9rem)] min-h-[26rem] shrink-0 flex-col overflow-hidden rounded-[18px] border border-line-subtle bg-surface shadow-card lg:h-auto lg:min-h-0 lg:flex-1 lg:shrink"
      aria-label={t("isla.thread.title")}
    >
      <header className="shrink-0 border-b border-line-subtle/80 px-4 py-3 md:px-6">
        <div className="mx-auto flex w-full max-w-3xl items-center gap-2.5">
          <span
            aria-hidden
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-accent-soft text-accent-ink"
          >
            <SparkIcon className="h-3 w-3" />
          </span>
          <h2 className="min-w-0 flex-1 truncate text-[13px] font-semibold text-ink">
            {activeTitle}
          </h2>
          <button
            type="button"
            onClick={startNewThread}
            className="inline-flex shrink-0 items-center gap-1 rounded-full border border-line-subtle bg-surface px-2.5 py-1 text-[11px] text-ink-muted transition-ui hover:border-line-strong hover:bg-surface-hover hover:text-ink"
          >
            <PlusIcon className="h-3 w-3" />
            {t("isla.thread.new")}
          </button>
        </div>
      </header>

      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        <div className="mx-auto flex min-h-full w-full max-w-3xl flex-col px-4 py-6 md:px-6">
          {messagesQuery.isLoading && messages.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
          ) : messagesQuery.isError && messages.length === 0 ? (
            <ErrorNotice
              message={t("isla.thread.loadFailed", { msg: (messagesQuery.error as Error).message })}
              onRetry={() => void messagesQuery.refetch()}
            />
          ) : messages.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center px-2 py-10 text-center">
              <span className="flex h-14 w-14 items-center justify-center rounded-full bg-accent-soft text-accent-ink ring-1 ring-accent-border/60">
                <SparkIcon className="h-5 w-5" />
              </span>
              <h3 className="mt-4 text-[16px] font-semibold tracking-tight text-ink">
                {t("isla.thread.emptyTitle")}
              </h3>
              <p className="mx-auto mt-1.5 max-w-sm text-[12px] leading-relaxed text-ink-subtle">
                {t("isla.thread.emptyDesc")}
              </p>
              <div className="mt-6 flex flex-wrap items-center justify-center gap-2">
                {STARTERS.map((starter) => {
                  const Icon = STARTER_ICONS[starter.key];
                  return (
                    <button
                      key={starter.key}
                      type="button"
                      onClick={() => {
                        setInput(t(starter.labelKey));
                        window.requestAnimationFrame(() =>
                          document.getElementById("chat-composer")?.focus(),
                        );
                      }}
                      className="inline-flex items-center gap-1.5 rounded-full border border-line-subtle bg-surface px-3 py-1.5 text-[11px] text-ink-muted transition-ui hover:border-accent-border hover:bg-accent-soft/50 hover:text-accent-ink"
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {t(starter.labelKey)}
                    </button>
                  );
                })}
              </div>
            </div>
          ) : (
            <div className="space-y-7">
              {messages.map((message, index) => {
                if (message.role === "user") {
                  return (
                    <article key={message.key} aria-label={t("common.you")} className="flex justify-end">
                      <p className="max-w-[85%] whitespace-pre-wrap rounded-[18px] rounded-br-[6px] border border-line-subtle bg-surface-sunken px-4 py-2.5 text-[--text-base] leading-[1.65] text-ink">
                        {message.content}
                      </p>
                    </article>
                  );
                }
                const turn = message.turn || {};
                const priorPrompt = messages
                  .slice(0, index)
                  .reverse()
                  .find((item) => item.role === "user")?.content;
                const noticeKey = evidenceNoticeKey(turn);
                const citations = turn.citations || [];
                const kind = turn.kind || "";
                const intentKey = turn.intent ? INTENT_LABEL[turn.intent] : undefined;
                const intentLabel = intentKey ? t(intentKey) : null;
                const errorFromTurn = turn.error?.message;
                return (
                  <article key={message.key} className="flex items-start gap-3">
                    <span
                      aria-hidden
                      className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-accent-border/60 bg-accent-soft text-accent-ink"
                    >
                      <SparkIcon className="h-3.5 w-3.5" />
                    </span>
                    <div className="min-w-0 flex-1 pt-0.5">
                      <header className="mb-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5">
                        <span className="text-[12px] font-semibold text-ink">Isla</span>
                        {intentLabel && (
                          <span className="inline-flex items-center gap-1 text-[10px] text-ink-subtle">
                            <span aria-hidden>·</span>
                            {t("isla.thread.intentLabel")} {intentLabel}
                            {turn.intent_source === "override"
                              ? ` · ${t("isla.thread.intentOverride")}`
                              : ""}
                          </span>
                        )}
                      </header>

                      {message.content ? (
                        <div className="a-prose prose prose-sm max-w-none !text-[--text-base] !leading-[1.75] dark:prose-invert prose-headings:mt-4 prose-headings:mb-2 prose-p:my-2 prose-ul:my-2 prose-ol:my-2 prose-li:my-1">
                          <Markdown content={message.content} />
                          {message.streaming && (
                            <span className="ml-0.5 inline-block h-[1.05em] w-[3px] translate-y-[2px] animate-pulse bg-accent align-middle" />
                          )}
                        </div>
                      ) : kind !== "task_proposal" && kind !== "memory_proposal" && !errorFromTurn && (
                        <p className="flex items-center gap-2 text-[11px] text-ink-subtle">
                          {message.streaming
                            ? t("isla.thread.working")
                            : t("isla.thread.noCitationDetected")}
                        </p>
                      )}

                      {turn.memory_context && turn.memory_context.length > 0 && (
                        <MemoryContextBlock items={turn.memory_context} />
                      )}

                      {kind === "memory_proposal" && turn.memory_proposal && (
                        <MemoryProposalCard
                          proposal={turn.memory_proposal}
                          conversationId={conversationId ?? undefined}
                          turnId={turn.turn_id}
                          onConfirmed={() => undefined}
                        />
                      )}
                      {kind === "task_proposal" && turn.task_proposal && (
                        <TaskProposalCard
                          proposal={turn.task_proposal}
                          projects={workspacesQuery.data ?? []}
                          linkedTaskId={turn.task_id}
                          conversationId={conversationId ?? undefined}
                          turnId={turn.turn_id}
                          onDispatched={() => {
                            queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
                          }}
                          onOpenExecution={setExecutionTaskId}
                        />
                      )}

                      {kind !== "memory_proposal" && kind !== "task_proposal" && citations.length > 0 && (
                        <CitationSection citations={citations} onOpen={setActiveCitation} />
                      )}
                      {noticeKey && (
                        <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-[--radius-lg] bg-surface-sunken/80 px-3 py-2 text-[11px] text-ink-muted">
                          <WarningIcon className="h-3.5 w-3.5 shrink-0 text-warning" />
                          <span className="min-w-0 flex-1">
                            {noticeKey === "isla.thread.evidenceDegraded"
                              ? t(noticeKey, { reason: turn.evidence_reason || "unavailable" })
                              : t(noticeKey)}
                          </span>
                          {priorPrompt && (
                            <>
                              <button
                                type="button"
                                className="a-btn a-btn-outline !px-2.5 !py-1 text-[11px]"
                                onClick={() => {
                                  openScope();
                                }}
                              >
                                {t("isla.thread.scopeApply")}
                              </button>
                              <button
                                type="button"
                                className="a-btn a-btn-outline !px-2.5 !py-1 text-[11px]"
                                onClick={() =>
                                  void send(priorPrompt, "answer", { mode: "off", sources: [] })
                                }
                              >
                                {t("isla.thread.evidenceDirect")}
                              </button>
                            </>
                          )}
                        </div>
                      )}
                      {(turn.scope || (!sending && priorPrompt)) && (
                        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px] text-ink-subtle">
                          {turn.scope && (
                            <button
                              type="button"
                              onClick={openScope}
                              className="inline-flex items-center gap-1 text-[11px] text-ink-subtle transition-ui hover:text-ink"
                            >
                              <BookIcon className="h-3.5 w-3.5" />
                              {turn.scope.has_kb
                                ? t("isla.thread.scopeExplicit", { n: turn.scope.sources.length })
                                : t("isla.thread.scopeOff")}
                            </button>
                          )}
                          {!sending && priorPrompt && (
                            <>
                              {turn.intent !== "answer" && (
                                <button
                                  type="button"
                                  onClick={() => void send(priorPrompt, "answer")}
                                  className={MESSAGE_ACTION_CLASS}
                                >
                                  {t("isla.thread.overrideAnswer")}
                                </button>
                              )}
                              {turn.intent !== "task" && (
                                <button
                                  type="button"
                                  onClick={() => void send(priorPrompt, "task")}
                                  className={MESSAGE_ACTION_CLASS}
                                >
                                  {t("isla.thread.overrideTask")}
                                </button>
                              )}
                              {turn.intent !== "memory" && (
                                <button
                                  type="button"
                                  onClick={() => void send(priorPrompt, "memory")}
                                  className={MESSAGE_ACTION_CLASS}
                                >
                                  {t("isla.thread.overrideMemory")}
                                </button>
                              )}
                            </>
                          )}
                        </div>
                      )}
                      <TraceDetails trace={turn.retrieval_trace_summary} />
                      {errorFromTurn && (
                        <p className="mt-2.5 rounded-[--radius-md] bg-danger-soft px-3 py-2 text-[11px] text-danger">
                          {errorFromTurn}
                        </p>
                      )}
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>

      <div className="shrink-0">
        {error && (
          <div className="mx-auto w-full max-w-[60rem] px-4 pt-2 md:px-6">
            <ErrorNotice message={error} onRetry={() => setError(null)} />
          </div>
        )}
        {scopeOpen && (
          <div className="mx-auto w-full max-w-[60rem] px-4 pt-3 md:px-6">
            <ScopePanel
              available={available}
              draft={scopeDraft}
              setDraft={setScopeDraft}
              excluded={excluded}
              canRetry={!!lastUserMessage}
              onClose={() => setScopeOpen(false)}
              onApply={() => {
                setScopeChoice(scopeDraft);
                setScopeOpen(false);
                recordIslaMetric("scope_changed", {
                  conversation_id: conversationId ?? undefined,
                  detail: scopeDraft.mode,
                });
              }}
              onApplyRetry={() => {
                setScopeChoice(scopeDraft);
                setScopeOpen(false);
                recordIslaMetric("scope_changed", {
                  conversation_id: conversationId ?? undefined,
                  detail: scopeDraft.mode,
                });
                if (lastUserMessage) void send(lastUserMessage, undefined, scopeDraft);
              }}
            />
          </div>
        )}
        <Composer
          value={input}
          onChange={setInput}
          onSubmit={submit}
          busy={sending}
          onStop={() => {
            recordIslaMetric("stop_requested", { conversation_id: conversationId ?? undefined });
            abortRef.current?.abort();
          }}
          placeholder={t("isla.thread.placeholder")}
          context={
            <>
              <button
                type="button"
                onClick={openScope}
                className="inline-flex items-center gap-1.5 rounded-full border border-line-subtle bg-surface px-2.5 py-1 text-[11px] text-ink-muted transition-ui hover:border-line-strong hover:bg-surface-hover hover:text-ink"
              >
                <BookIcon className="h-3.5 w-3.5" />
                {scopeLabel}
              </button>
              <label className="relative inline-flex items-center gap-1.5 rounded-full border border-line-subtle bg-surface px-2.5 py-1 text-[11px] text-ink-muted transition-ui hover:border-line-strong">
                <SparkIcon className="h-3.5 w-3.5" />
                <span>{t("isla.thread.intentLabel")}</span>
                <select
                  aria-label={t("isla.thread.intentLabel")}
                  value={intentChoice}
                  onChange={(event) => setIntentChoice(event.target.value as "auto" | IslaIntent)}
                  className="cursor-pointer appearance-none bg-transparent pr-4 text-[11px] font-medium text-ink-muted outline-none"
                >
                  <option value="auto">{t("isla.thread.intentAuto")}</option>
                  <option value="answer">{t("isla.thread.intentAnswer")}</option>
                  <option value="research">{t("isla.thread.intentResearch")}</option>
                  <option value="task">{t("isla.thread.intentTask")}</option>
                  <option value="memory">{t("isla.thread.intentMemory")}</option>
                </select>
                <ChevronDownIcon className="pointer-events-none absolute right-2 h-3 w-3 text-ink-subtle" />
              </label>
              {lastScope?.excluded && lastScope.excluded.length > 0 && (
                <span className="inline-flex items-center gap-1 text-[11px] text-warning">
                  <WarningIcon className="h-3.5 w-3.5" />
                  {t("isla.thread.scopeExcluded", { n: lastScope.excluded.length })}
                </span>
              )}
            </>
          }
        />
      </div>
      {activeCitation && (
        <SourceDrawer citation={activeCitation} onClose={() => setActiveCitation(null)} />
      )}
      {executionTaskId && (
        <TaskExecutionDrawer
          taskId={executionTaskId}
          sources={available}
          onClose={() => setExecutionTaskId(null)}
        />
      )}
    </section>
  );
}
