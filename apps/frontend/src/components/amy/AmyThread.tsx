import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { buildAPI, type BuildContextRef, type BuildWorkspace } from "../../api/build";
import { conversationAPI, type StoredMessage } from "../../api/converstion";
import { personalAPI } from "../../api/personal";
import {
  getAmyScope,
  recordAmyMetric,
  respondAmyInteraction,
  streamAmyTurn,
  type AmyCitation,
  type AmyEvent,
  type AmyMemoryChange,
  type AmyMemoryMode,
  type AmyMemoryContext,
  type AmyScope,
  type AmySourceRef,
  type AmyTaskProposal,
  type AmyTurnMeta,
} from "../../api/amy";
import {
  AgentInteractionCard,
  AgentModeBadge,
  AgentToolList,
} from "./AgentActivity";
import {
  applyAgentEvent,
  applyAssistantStreamEvent,
  setInteractionStatus,
} from "./agentTurn";
import { paAPI, type PaTaskSpec, type PaTaskTemplate } from "../../api/pa";
import { useCurrentUser } from "../../hooks/useAuth";
import { documentAPI } from "../../api/rag";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import {
  PA_DISPATCH_MODES,
  buildComposerDispatchSpec,
  buildProposalDispatchSpec,
  dispatchErrorMessage,
  effectiveProposalTemplateId,
  type PaDispatchMode,
} from "../../utils/pa";
import { effectiveTemplateId, templateDisplayName } from "../../utils/templates";
import Markdown from "../Markdown";
import { Composer, ErrorNotice } from "../chat";
import { AttachmentChips } from "../attachments";
import { ContextRefPicker } from "../build/ContextRefPicker";
import { LocalRefsPicker } from "../build/LocalRefsPicker";
import { TaskTemplateDialog } from "../pa/TaskTemplateDialog";
import { InlineTaskCard, TaskExecutionDrawer } from "./AmyTaskExecution";
import { useChatAttachments, attachmentPayload } from "../../hooks/useChatAttachments";
import { useWorkspace } from "../../workspace/useWorkspace";
import { taskDrawerParam, withTaskDrawerParam } from "../../utils/amy";
import { mergeContextRef, pruneRootContextRefs } from "../../utils/buildContext";
import { Modal } from "../ui";
import type { MsgKey as ThreadMsgKey } from "../../i18n";
import { CompanionAvatar } from "./CompanionAvatar";
import {
  BookIcon,
  ChatIcon,
  CheckIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  CloseIcon,
  EditIcon,
  FileIcon,
  LayersIcon,
  PlusIcon,
  QuoteIcon,
  WarningIcon,
} from "../icons";

export interface ThreadMessage {
  key: string;
  serverId?: string;
  role: "user" | "assistant";
  content: string;
  streaming?: boolean;
  turn?: AmyTurnMeta;
  attachments?: { name: string; size?: number | null; truncated?: boolean }[];
  contextRefs?: BuildContextRef[];
}

type ScopeChoice = { mode: "auto" | "explicit" | "off"; sources: AmySourceRef[] };

const STARTERS: { key: "qa" | "task" | "memory"; labelKey: MsgKey }[] = [
  { key: "qa", labelKey: "amy.thread.starterQa" },
  { key: "task", labelKey: "amy.thread.starterTask" },
  { key: "memory", labelKey: "amy.thread.starterMemory" },
];
const STARTER_ICONS = { qa: BookIcon, task: LayersIcon, memory: EditIcon } as const;
const MEMORY_MODES: { value: AmyMemoryMode; labelKey: MsgKey }[] = [
  { value: "auto", labelKey: "amy.thread.memoryModeAuto" },
  { value: "inject_only", labelKey: "amy.thread.memoryModeInjectOnly" },
  { value: "off", labelKey: "amy.thread.memoryModeOff" },
];
const MESSAGE_ACTION_CLASS =
  "text-[11px] text-ink-subtle underline-offset-2 transition-ui hover:text-accent-ink hover:underline";

function pairKey(source: AmySourceRef) {
  return `${source.database_name}/${source.collection_name}`;
}

function defaultScopeFromUser(user: { preferences?: Record<string, unknown> | null } | undefined): ScopeChoice {
  const raw = (user?.preferences as Record<string, unknown> | null | undefined)?.amy_defaults as
    | { knowledge_default_enabled?: boolean; knowledge_default_scope?: { mode?: string; sources?: AmySourceRef[] } }
    | undefined;
  if (!raw?.knowledge_default_enabled) return { mode: "off", sources: [] };
  const scope = raw.knowledge_default_scope;
  if (scope?.mode === "explicit" && (scope.sources?.length ?? 0) > 0) {
    return { mode: "explicit", sources: scope.sources ?? [] };
  }
  return { mode: "auto", sources: [] };
}

function mapStoredMessage(message: StoredMessage): ThreadMessage | null {
  const turn = (message.meta?.turn && typeof message.meta.turn === "object"
    ? (message.meta.turn as AmyTurnMeta)
    : undefined) || undefined;
  if (message.role === "user") {
    const rawAttachments = message.meta?.attachments;
    const rawContextRefs = message.meta?.context_refs;
    return {
      key: message.id || `user-${message.created_at || ""}`,
      serverId: message.id,
      role: "user",
      content: message.content || "",
      attachments: Array.isArray(rawAttachments)
        ? (rawAttachments as { name: string; size?: number | null; truncated?: boolean }[])
        : undefined,
      contextRefs: Array.isArray(rawContextRefs)
        ? (rawContextRefs.filter(
            (item) => item && typeof item === "object",
          ) as BuildContextRef[])
        : undefined,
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

function evidenceNoticeKey(turn: AmyTurnMeta): MsgKey | null {
  if (turn.evidence_status === "none" || turn.evidence_status === "insufficient") {
    return "amy.thread.evidenceNone";
  }
  if (turn.evidence_status === "degraded") return "amy.thread.evidenceDegraded";
  if (turn.evidence_reason === "direct") return "amy.thread.evidenceDirect";
  if (turn.evidence_reason === "no_kb") return "amy.thread.evidenceNoKb";
  return null;
}

function MemoryContextBlock({ items }: { items: AmyMemoryContext[] }) {
  const { t } = useI18n();
  if (!items.length) return null;
  return (
    <div className="mt-2 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken px-3 py-2">
      <p className="text-[10px] font-medium text-ink-muted">
        {t("amy.thread.memoryContextTitle")}
        <span className="ml-1.5 font-normal text-ink-subtle">
          {t("amy.thread.memoryContextProvided")}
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
      <Link to="/amy?tab=memory" className="mt-1 inline-block text-[10px] text-accent-ink hover:underline">
        {t("amy.viewInMemory")}
      </Link>
    </div>
  );
}

export function ProjectContextBlock({
  context,
  onSendMessage,
  onNewTask,
}: {
  context: AmyTurnMeta["project_context"];
  onSendMessage?: (text: string) => Promise<void> | void;
  onNewTask?: () => void;
}) {
  const { t } = useI18n();
  const [composing, setComposing] = useState(false);
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const projects = context?.projects ?? [];
  if (!projects.length) return null;
  const submitMessage = async () => {
    const text = message.trim();
    if (!text || !onSendMessage || sending) return;
    setSending(true);
    setSendError(null);
    try {
      await onSendMessage(text);
      setMessage("");
      setComposing(false);
      setSent(true);
    } catch (err) {
      setSendError((err as Error).message || t("amy.projectSendError"));
    } finally {
      setSending(false);
    }
  };
  return (
    <div
      className="mt-2 rounded-[--radius-lg] border border-accent-border/50 bg-accent-soft/40 px-3 py-2"
      data-testid="amy-project-context"
    >
      <p className="text-[10px] font-medium text-ink-muted">
        {t("amy.projectContextTitle")}
      </p>
      <ul className="mt-1.5 space-y-1.5">
        {projects.map((project) => {
          const firstCheckpoint = project.checkpoint_ids[0];
          const firstSession = project.session_ids[0];
          return (
          <li key={project.id} className="text-[11px] leading-relaxed text-ink-muted">
            <span className="font-medium text-ink">{project.name}</span>
            <span className="ml-1.5 text-[10px] text-ink-subtle">
              {t("amy.projectContextRevision", { rev: project.revision })}
            </span>
            {firstCheckpoint !== undefined && (
              <span className="ml-1.5 text-[10px] text-ink-subtle">
                {t("amy.projectContextCheckpoint", { id: firstCheckpoint })}
              </span>
            )}
            <span className="mt-1 flex flex-wrap gap-3">
              {firstSession && (
                <Link
                  to={`/build/${firstSession}`}
                  className="text-[10px] text-accent-ink hover:underline"
                >
                  {t("amy.projectContextOpenBuild")}
                </Link>
              )}
            </span>
          </li>
          );
        })}
      </ul>
      {(onSendMessage || onNewTask) && (
        <div className="mt-2 space-y-1.5 border-t border-accent-border/30 pt-2">
          <div className="flex flex-wrap items-center gap-1.5">
            {onSendMessage && (
              <button
                type="button"
                className="a-btn a-btn-outline !py-0.5 text-[10px]"
                onClick={() => {
                  setComposing((value) => !value);
                  setSent(false);
                }}
              >
                {t("amy.projectSendMessage")}
              </button>
            )}
            {onNewTask && (
              <button
                type="button"
                className="a-btn a-btn-outline !py-0.5 text-[10px]"
                onClick={onNewTask}
              >
                {t("amy.projectNewTask")}
              </button>
            )}
            {sent && (
              <span className="text-[10px] text-success">{t("amy.projectSendSent")}</span>
            )}
          </div>
          {composing && onSendMessage && (
            <div className="space-y-1.5">
              <textarea
                aria-label={t("amy.projectSendPlaceholder")}
                className="a-input text-[11px]"
                rows={2}
                value={message}
                maxLength={8000}
                placeholder={t("amy.projectSendPlaceholder")}
                disabled={sending}
                onChange={(event) => setMessage(event.target.value)}
              />
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="a-btn a-btn-primary !py-0.5 text-[10px]"
                  disabled={sending || !message.trim()}
                  onClick={() => void submitMessage()}
                >
                  {sending ? t("amy.projectSending") : t("amy.projectSendSubmit")}
                </button>
                <button
                  type="button"
                  className="a-btn a-btn-ghost !py-0.5 text-[10px]"
                  disabled={sending}
                  onClick={() => setComposing(false)}
                >
                  {t("common.cancel")}
                </button>
              </div>
              {sendError && (
                <p className="text-[10px] text-danger">{sendError}</p>
              )}
            </div>
          )}
        </div>
      )}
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
        {t("amy.thread.traceTitle")}
        <span className="ml-2 tnum">
          {t("amy.thread.traceRounds", { n: rounds })} · {t("amy.thread.traceCandidates", { n: candidates })}
          {elapsed > 0 ? ` · ${t("amy.thread.traceElapsed", { ms: elapsed })}` : ""}
        </span>
      </summary>
      <div className="mt-1.5 space-y-1 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2">
        {queries.length > 0 && <p className="break-all">查询：{queries.join(" / ")}</p>}
        {degraded && (
          <p className="text-warning">{t("amy.thread.traceDegraded", { reason: degraded })}</p>
        )}
      </div>
    </details>
  );
}

function SourceDrawer({
  citation,
  onClose,
}: {
  citation: AmyCitation;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const documentId = citation.document_id;
  const chunksQuery = useQuery({
    queryKey: ["amy", "source", documentId],
    queryFn: () => documentAPI.getChunks(documentId!),
    enabled: !!documentId && citation.available !== false,
  });
  const chunks = chunksQuery.data ?? [];
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/30" role="dialog" aria-modal="true">
      <button
        type="button"
        aria-label={t("amy.thread.sourceClose")}
        className="min-w-0 flex-1 cursor-default"
        onClick={onClose}
      />
      <aside className="flex h-full w-full max-w-xl flex-col overflow-hidden border-l border-line bg-surface shadow-pop">
        <header className="flex items-start gap-3 border-b border-line-subtle px-4 py-3">
          <div className="min-w-0 flex-1">
            <p className="text-[10px] font-medium uppercase tracking-wide text-ink-subtle">
              {t("amy.thread.sourceTitle")}
            </p>
            <h2 className="mt-0.5 break-words text-[--text-sm] font-semibold text-ink">
              {citation.title || t("amy.thread.sourceUnavailable")}
            </h2>
            <p className="mt-0.5 text-[11px] text-ink-subtle">
              {[citation.database_name, citation.collection_name].filter(Boolean).join(" / ")}
              {citation.chunk_id != null
                ? ` · ${t("amy.thread.sourceChunk", { id: citation.chunk_id })}`
                : ""}
            </p>
            {(citation.version_label || citation.status || citation.valid_from) && (
              <p className="mt-0.5 text-[10px] text-ink-subtle tnum">
                {citation.version_label || citation.status
                  ? t("amy.thread.sourceVersion", {
                      v: citation.version_label || "—",
                      status: citation.status || "active",
                    })
                  : ""}
                {citation.valid_from ? ` · ${String(citation.valid_from).slice(0, 10)}` : ""}
                {citation.section_path ? ` · ${citation.section_path}` : ""}
                {citation.page != null ? ` · p.${citation.page}` : ""}
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="a-btn a-btn-outline shrink-0 !py-1 text-[11px]"
          >
            {t("amy.thread.sourceClose")}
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
              <p className="text-[11px] text-ink-subtle">{t("amy.thread.memoryContextProvided")}</p>
            ) : (
              <p className="text-[11px] text-ink-subtle">{t("amy.thread.sourceUnavailable")}</p>
            )
          ) : citation.available === false ? (
            <p className="text-[11px] text-ink-subtle">{t("amy.thread.sourceUnavailable")}</p>
          ) : chunksQuery.isLoading ? (
            <p className="text-[11px] text-ink-subtle">{t("amy.thread.sourceLoading")}</p>
          ) : chunksQuery.isError ? (
            <ErrorNotice message={(chunksQuery.error as Error).message} />
          ) : chunks.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("amy.thread.sourceUnavailable")}</p>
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
                      {t("amy.thread.sourceChunk", { id: chunk.id })}
                      {active && <span className="text-accent-ink">· {t("amy.thread.sourceOpen")}</span>}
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
  citations: AmyCitation[];
  onOpen: (citation: AmyCitation) => void;
}) {
  const { t } = useI18n();
  if (!citations.length) return null;
  const cited = citations.filter((item) => item.usage === "cited").length;
  return (
    <section className="mt-3.5 rounded-[--radius-xl] border border-line-subtle bg-surface-sunken/60 px-2.5 py-3">
      <header className="flex items-center gap-2 px-1.5 text-[11px] text-ink-subtle">
        <QuoteIcon className="h-3.5 w-3.5" />
        <span className="font-medium text-ink-muted">{t("amy.thread.sourceTitle")}</span>
        <span className="ml-auto text-[10px] font-normal tnum">
          {citations.length}
          {cited > 0 ? ` · ${t("amy.thread.sourceUsed")} ${cited}` : ""}
        </span>
      </header>
      <ol className="mt-1.5 space-y-0.5">
        {citations.map((citation) => {
          const status =
            citation.usage === "cited"
              ? t("amy.thread.sourceUsed")
              : citation.usage === "unavailable" || citation.available === false
                ? t("amy.thread.sourceUnavailable")
                : t("amy.thread.sourceRetrieved");
          const locator = citation.chunk_id != null
            ? t("amy.thread.sourceChunk", { id: citation.chunk_id })
            : citation.source_type === "memory"
              ? t("amy.thread.memoryContextTitle")
              : t("amy.thread.sourceNoLocator");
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
                    {citation.title || t("amy.thread.sourceUnavailable")}
                  </span>
                  {citation.snippet && (
                    <span className="mt-0.5 line-clamp-2 block text-[11px] leading-relaxed text-ink-muted">
                      {citation.snippet}
                    </span>
                  )}
                  <span className="mt-1 block truncate text-[10px] text-ink-subtle">
                    {[
                      status,
                      citation.version_label
                        ? t("amy.thread.sourceVersion", {
                            v: citation.version_label,
                            status: citation.status || "active",
                          })
                        : citation.status && citation.status !== "active"
                          ? citation.status
                          : "",
                      citation.valid_from ? String(citation.valid_from).slice(0, 10) : "",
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
          {t("amy.thread.noCitationDetected")}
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
        {t("amy.memorySaved")}
        <Link to="/amy?tab=memory" className="ml-2 underline">
          {t("amy.viewInMemory")}
        </Link>
      </div>
    );
  }
  if (state === "cancelled") {
    return <p className="mt-2 text-[11px] text-ink-subtle">{t("amy.cancel")}</p>;
  }
  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await paAPI.writeMemory({ text: proposal.text, why: proposal.why, confirm: true });
      recordAmyMetric("memory_confirmed", { conversation_id: conversationId, turn_id: turnId });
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
          {t("amy.thread.memoryProposalTitle")}
        </h3>
      </header>
      <div className="px-4 py-3.5">
        <p className="text-[11px] leading-relaxed text-ink-subtle">{t("amy.memoryConfirmDesc")}</p>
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
            {t("amy.cancel")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-primary !px-3.5 !py-1.5 text-[12px]"
            disabled={busy}
            onClick={() => void confirm()}
          >
            {busy ? t("amy.memorySaving") : t("amy.memoryConfirm")}
          </button>
        </div>
      </div>
    </section>
  );
}

function TaskProposalCard({
  proposal,
  linkedTaskId,
  conversationId,
  turnId,
  workspaces,
  allWorkspaces,
  templates,
  onDispatched,
  onOpenExecution,
  onDispatch,
}: {
  proposal: AmyTaskProposal;
  linkedTaskId?: string;
  conversationId?: string;
  turnId?: string;
  workspaces: BuildWorkspace[];
  allWorkspaces: BuildWorkspace[];
  templates: PaTaskTemplate[];
  onDispatched: () => void;
  onOpenExecution: (taskId: string) => void;
  onDispatch: (spec: PaTaskSpec) => Promise<string>;
}) {
  const { t } = useI18n();
  const [state, setState] = useState<"pending" | "cancelled" | "dispatched">(
    linkedTaskId ? "dispatched" : "pending",
  );
  const [taskId, setTaskId] = useState<string | null>(linkedTaskId || null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const effectiveTaskId = linkedTaskId || taskId;
  if (state === "dispatched" || effectiveTaskId) {
    return effectiveTaskId ? (
      <div className="mt-2 space-y-1">
        <InlineTaskCard taskId={effectiveTaskId} onOpen={onOpenExecution} />
      </div>
    ) : (
      <p className="mt-2 text-[11px] text-success">{t("amy.taskDispatched")}</p>
    );
  }
  if (state === "cancelled") {
    return <p className="mt-2 text-[11px] text-ink-subtle">{t("amy.cancel")}</p>;
  }
  const spec = proposal.spec as unknown as PaTaskSpec;
  // 展示与派发读取同一份提案字段：提案自身 workspace + 模板，不混入当前 composer 状态。
  const templateId = effectiveProposalTemplateId(proposal.spec, templates);
  const templateLabel = templateId
    ? templateDisplayName(
        templates.find((item) => item.id === templateId) ?? { id: templateId, name: templateId },
        t,
      )
    : "";
  const proposalRef =
    proposal.spec.project_ref && typeof proposal.spec.project_ref === "object"
      ? (proposal.spec.project_ref as Record<string, unknown>)
      : {};
  const projectRefId = String(
    proposalRef.workspace_id || proposalRef.project_id || proposal.project?.id || "",
  );
  const workspaceLabel =
    workspaces.find((item) => item.id === projectRefId)?.name ||
    allWorkspaces.find((item) => item.id === projectRefId)?.name ||
    proposal.project?.name ||
    "";
  const dispatch = async () => {
    setBusy(true);
    setError(null);
    try {
      const built = buildProposalDispatchSpec({
        spec: proposal.spec,
        project: proposal.project,
        workspaces,
        allWorkspaces,
        templates,
      });
      const id = await onDispatch(built);
      setTaskId(id);
      recordAmyMetric("task_confirmed", {
        conversation_id: conversationId,
        turn_id: turnId,
        task_id: id,
      });
      setState("dispatched");
      onDispatched();
    } catch (err) {
      setError(dispatchErrorMessage(err, t));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section
      className="mt-3 overflow-hidden rounded-[--radius-xl] border border-accent-border/70 bg-surface shadow-card"
      data-testid="quick-dispatch-proposal"
    >
      <header className="flex items-center gap-2 border-b border-line-subtle bg-accent-soft/35 px-3.5 py-2.5">
        <LayersIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
        <h3 className="min-w-0 flex-1 truncate text-[12px] font-semibold text-ink">
          {spec.title || t("quickDispatch.proposalTitle")}
        </h3>
        {templateLabel && (
          <span className="shrink-0 rounded-full border border-line-subtle bg-surface px-2 py-0.5 text-[10px] text-ink-subtle">
            {templateLabel}
          </span>
        )}
        {workspaceLabel && (
          <span className="shrink-0 rounded-full border border-line-subtle bg-surface px-2 py-0.5 text-[10px] text-ink-subtle">
            {workspaceLabel}
          </span>
        )}
      </header>
      <div className="px-3.5 py-3">
        <p className="line-clamp-3 whitespace-pre-wrap text-[12px] leading-relaxed text-ink-muted">
          {spec.goal}
        </p>
        <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
          {t("quickDispatch.proposalHint")}
        </p>
        {error && (
          <div className="mt-2">
            <ErrorNotice message={error} />
          </div>
        )}
        <div className="mt-3 flex items-center justify-end gap-2">
          <button
            type="button"
            className="a-btn a-btn-ghost !py-1 text-[11px]"
            disabled={busy}
            onClick={() => {
              recordAmyMetric("task_cancelled", {
                conversation_id: conversationId,
                turn_id: turnId,
              });
              setState("cancelled");
            }}
          >
            {t("quickDispatch.dismiss")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={busy}
            onClick={() => void dispatch()}
          >
            {busy ? t("quickDispatch.dispatching") : t("quickDispatch.dispatch")}
          </button>
        </div>
      </div>
    </section>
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
  available: AmySourceRef[];
  draft: ScopeChoice;
  setDraft: (next: ScopeChoice) => void;
  excluded: AmyScope["excluded"];
  onApply: () => void;
  onApplyRetry: () => void;
  onClose: () => void;
  canRetry: boolean;
}) {
  const { t } = useI18n();
  const grouped = useMemo(() => {
    const map = new Map<string, AmySourceRef[]>();
    for (const item of available) {
      const list = map.get(item.database_name) || [];
      list.push(item);
      map.set(item.database_name, list);
    }
    return Array.from(map.entries());
  }, [available]);
  const selectedKeys = new Set(draft.sources.map(pairKey));
  const toggle = (source: AmySourceRef) => {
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
          <h3 className="text-[13px] font-semibold text-ink">{t("amy.thread.scopePanelTitle")}</h3>
          <p className="mt-0.5 leading-relaxed text-ink-subtle">{t("amy.thread.scopeAutoHint")}</p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label={t("amy.thread.scopeCancel")}
          title={t("amy.thread.scopeCancel")}
          className="rounded-[--radius-sm] p-1 text-ink-subtle transition-ui hover:bg-surface-hover hover:text-ink"
        >
          <CloseIcon className="h-3.5 w-3.5" />
        </button>
      </div>
      {available.length === 0 && (
        <p className="mt-2 text-ink-subtle">{t("amy.thread.scopeNoKb")}</p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          aria-pressed={draft.mode === "auto"}
          className={choiceClass(draft.mode === "auto")}
          onClick={() => setDraft({ mode: "auto", sources: [] })}
        >
          {draft.mode === "auto" && <CheckIcon className="h-3 w-3" />}
          {t("amy.thread.scopeAuto", { n: available.length })}
        </button>
      </div>
      {available.length > 0 && (
        <div className="mt-3 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/70 px-3 py-2.5">
          <p className="text-[10px] font-medium tracking-wide text-ink-subtle">
            {draft.mode === "explicit" && draft.sources.length > 0
              ? t("amy.thread.scopeExplicit", { n: draft.sources.length })
              : t("amy.thread.scopeSourcesLabel")}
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
          {t("amy.thread.scopeExcluded", { n: excluded.length })}:{" "}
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
          {t("amy.thread.scopeApply")}
        </button>
        {canRetry && (
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={emptyExplicit}
            onClick={onApplyRetry}
          >
            {t("amy.thread.scopeRetry")}
          </button>
        )}
      </div>
    </section>
  );
}

export function AmyThread({ initialDraft = "" }: { initialDraft?: string }) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const { data: currentUser } = useCurrentUser();
  const [searchParams, setSearchParams] = useSearchParams();
  const {
    activeWorkspace,
    activeWorkspaceId: effectiveWorkspaceId,
    setActiveWorkspaceId,
    workspaces: workspaceOptions,
    allWorkspaces,
    requestOpenSwitcher,
  } = useWorkspace();
  const projectParam = effectiveWorkspaceId || undefined;
  const rawThreadParam = searchParams.get("thread");
  const executionTaskId = taskDrawerParam(searchParams);
  const openExecutionTask = useCallback(
    (taskId: string) => {
      setSearchParams(withTaskDrawerParam(searchParams, taskId), { replace: true });
    },
    [searchParams, setSearchParams],
  );
  const closeExecutionTask = useCallback(() => {
    setSearchParams(withTaskDrawerParam(searchParams, null), { replace: true });
  }, [searchParams, setSearchParams]);
  const workspaceReadOnly = Boolean(
    activeWorkspace &&
      (activeWorkspace.can_write === false || activeWorkspace.access === "read"),
  );
  // null = 跟随用户的“新对话默认”；用户在当前线程里手动改过才写 override。
  const [newCompanionId, setNewCompanionId] = useState(
    () => searchParams.get("companion") || "amy",
  );
  const [scopeChoiceOverride, setScopeChoice] = useState<ScopeChoice | null>(null);
  const scopeChoice = scopeChoiceOverride ?? defaultScopeFromUser(currentUser);
  const [scopeDraft, setScopeDraft] = useState<ScopeChoice | null>(null);
  const effectiveScopeDraft = scopeDraft ?? scopeChoice;
  const [scopeOpen, setScopeOpen] = useState(false);
  const threadsQuery = useQuery({
    queryKey: ["amy", "threads"],
    queryFn: () => conversationAPI.list(),
  });
  const amyThreads = useMemo(
    () => (threadsQuery.data ?? []).filter((item) => item.mode === "amy"),
    [threadsQuery.data],
  );
  const workspaceThreads = useMemo(
    () =>
      amyThreads.filter(
        (item) => !item.workspace_id || item.workspace_id === effectiveWorkspaceId,
      ),
    [amyThreads, effectiveWorkspaceId],
  );
  // 线程列表加载完成前不能断言“不属于当前 workspace”，否则深链会被误判成新会话。
  const threadFromOtherWorkspace = Boolean(
    threadsQuery.isSuccess &&
      rawThreadParam &&
      rawThreadParam !== "new" &&
      !workspaceThreads.some((item) => item.id === rawThreadParam),
  );
  const threadParam = threadFromOtherWorkspace ? "new" : rawThreadParam;
  useEffect(() => {
    if (!threadFromOtherWorkspace || !rawThreadParam) return;
    const next = new URLSearchParams(searchParams);
    next.set("thread", "new");
    next.delete("draft");
    next.delete("task");
    setSearchParams(next, { replace: true });
  }, [threadFromOtherWorkspace, rawThreadParam, searchParams, setSearchParams]);
  const scopeQuery = useQuery({
    queryKey: ["amy", "scope"],
    queryFn: getAmyScope,
    staleTime: 30_000,
    enabled: scopeChoice.mode !== "off" || scopeOpen,
  });
  const activeThreadId = useMemo(() => {
    if (threadParam === "new") return null;
    if (threadParam) return threadParam;
    return workspaceThreads[0]?.id ?? null;
  }, [threadParam, workspaceThreads]);

  const messagesQuery = useQuery({
    queryKey: ["amy", "messages", activeThreadId],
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
  const [input, setInput] = useState(() => initialDraft);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeCitation, setActiveCitation] = useState<AmyCitation | null>(null);
  const [lastScope, setLastScope] = useState<AmyScope | null>(null);
  const {
    attachments,
    uploading,
    addFiles,
    removeAttachment,
    clearAttachments,
    meta: attachmentMeta,
  } = useChatAttachments();
  const [contextRefs, setContextRefs] = useState<BuildContextRef[]>([]);
  const [refsModalOpen, setRefsModalOpen] = useState(false);
  const [slashOpen, setSlashOpen] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const advancedRef = useRef<HTMLDivElement>(null);
  const [templateId, setTemplateId] = useState("standard");
  const [templateDialogOpen, setTemplateDialogOpen] = useState(false);
  const [quickDispatchMode, setQuickDispatchMode] = useState<PaDispatchMode>("auto");
  const [quickPolicy, setQuickPolicy] = useState<"standard" | "strict">("standard");
  const [quickSessionId, setQuickSessionId] = useState("");
  const [dispatchBusy, setDispatchBusy] = useState(false);
  const [taskProposeBusy, setTaskProposeBusy] = useState(false);
  const templatesQuery = useQuery({
    queryKey: ["pa", "task-templates"],
    queryFn: paAPI.listTaskTemplates,
    staleTime: 30_000,
  });
  const templates = templatesQuery.data?.items ?? [];
  const builtinTemplates = templates.filter((item) => item.builtin);
  const customTemplates = templates.filter((item) => !item.builtin);
  const selectedTemplateId = effectiveTemplateId(templateId, templates);
  const selectedTemplate = templates.find((item) => item.id === selectedTemplateId) ?? null;
  const sessionsQuery = useQuery({
    queryKey: ["build", "sessions", "workspace", effectiveWorkspaceId],
    queryFn: () =>
      buildAPI.sessions({ workspace_id: effectiveWorkspaceId!, limit: 50 }),
    enabled:
      advancedOpen &&
      quickDispatchMode === "existing_session" &&
      Boolean(effectiveWorkspaceId),
  });
  // 线程级记忆三态：以服务端该线程的设置为准，本线程内切换先写本地 override；
  // 线程 id 不匹配时自动跟随服务端值，无需在 effect 里 setState。
  const [memoryModeOverride, setMemoryModeOverride] = useState<{
    threadId: string | null;
    mode: AmyMemoryMode;
  } | null>(null);
  const activeThreadSummary = amyThreads.find((item) => item.id === activeThreadId);
  const storedMemoryMode = activeThreadSummary?.memory_mode;
  const memoryMode: AmyMemoryMode =
    memoryModeOverride?.threadId === activeThreadId
      ? memoryModeOverride.mode
      : storedMemoryMode === "inject_only" || storedMemoryMode === "off"
        ? storedMemoryMode
        : "auto";
  const companionsQuery = useQuery({
    queryKey: ["personal", "memory-home", "companions"],
    queryFn: () => personalAPI.companions(),
    staleTime: 30_000,
  });
  const companions = companionsQuery.data?.items ?? [];
  const storedCompanionId = activeThreadSummary?.companion_id || newCompanionId || "amy";
  const isNewThread = threadParam === "new" || !activeThreadId;
  const activeCompanionId = isNewThread ? newCompanionId : storedCompanionId;
  const companionChoices = companions.length
    ? companions.filter((c) => !c.archived || c.id === activeCompanionId)
    : [{ id: "amy", name: "Amy", tagline: "", color: "rose", space: "relationship:amy", is_default: true, archived: false }];
  const companionName = (id?: string) => {
    const cid = id || "amy";
    return companions.find((c) => c.id === cid)?.name || (cid === "amy" ? "Amy" : cid);
  };
  const activeCompanion = companions.find((c) => c.id === activeCompanionId) ?? {
    id: activeCompanionId,
    name: companionName(activeCompanionId),
    color: activeCompanionId === "amy" ? "rose" : "slate",
    is_default: activeCompanionId === "amy",
  };
  const activeCompanionName = activeCompanion.name;
  const [memoryMenuOpen, setMemoryMenuOpen] = useState(false);
  const memoryMenuRef = useRef<HTMLDivElement>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const historyRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const activeAgentSessionRef = useRef<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [messages.length, sending, scopeOpen]);

  useEffect(() => {
    if (!historyOpen) return;
    const onDoc = (event: MouseEvent) => {
      if (!historyRef.current?.contains(event.target as Node)) setHistoryOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setHistoryOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [historyOpen]);

  useEffect(() => {
    if (!memoryMenuOpen) return;
    const onDoc = (event: MouseEvent) => {
      if (!memoryMenuRef.current?.contains(event.target as Node)) setMemoryMenuOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMemoryMenuOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [memoryMenuOpen]);

  useEffect(() => {
    if (!advancedOpen) return;
    const onDoc = (event: MouseEvent) => {
      if (!advancedRef.current?.contains(event.target as Node)) setAdvancedOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setAdvancedOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [advancedOpen]);

  const chooseMemoryMode = async (mode: AmyMemoryMode) => {
    setMemoryModeOverride({ threadId: activeThreadId, mode });
    setMemoryMenuOpen(false);
    if (!activeThreadId) return;
    try {
      await conversationAPI.setMemoryMode(activeThreadId, mode);
      queryClient.invalidateQueries({ queryKey: ["amy", "threads"] });
    } catch (err) {
      setError((err as Error).message || t("errors.requestFailed"));
      setMemoryModeOverride(null);
      queryClient.invalidateQueries({ queryKey: ["amy", "threads"] });
    }
  };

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
    async (rawText: string, overrideScope?: ScopeChoice) => {
      const text = rawText.trim();
      if (!text || sending) return;
      const now = Date.now();
      const userKey = `local-user-${now}`;
      const assistantKey = `local-assistant-${now}`;
      const chosenScope = overrideScope ?? scopeChoice;
      const scopePayload = {
        mode: chosenScope.mode,
        sources: chosenScope.mode === "explicit" ? chosenScope.sources : [],
      };
      conversationIdRef.current = conversationId || null;
      const pendingAttachments = attachmentMeta;
      const pendingRefs = contextRefs;
      mutateMessages((prev) => [
        ...prev,
        {
          key: userKey,
          role: "user",
          content: text,
          attachments: pendingAttachments,
          contextRefs: pendingRefs,
        },
        {
          key: assistantKey,
          role: "assistant",
          content: "",
          streaming: true,
          turn: {
            route: "answer",
            status: "streaming",
          },
        },
      ]);
      setInput("");
      setError(null);
      setSending(true);
      const controller = new AbortController();
      abortRef.current = controller;
      const sentAttachments = attachmentPayload(attachments);
      const sentRefs = contextRefs;
      clearAttachments();
      setContextRefs([]);
      await streamAmyTurn(
        {
          message: text,
          conversation_id: conversationId || undefined,
          // Existing threads keep their bound companion server-side; only new threads choose one.
          companion_id: conversationId ? undefined : activeCompanionId,
          memory_mode: memoryMode,
          ...(effectiveWorkspaceId ? { workspace_id: effectiveWorkspaceId } : {}),
          attachments: sentAttachments,
          context_refs: sentRefs,
          scope: scopePayload,
        },
        (event: AmyEvent) => {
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
                  route: typeof event.route === "string" ? event.route : "answer",
                  status: "streaming",
                },
              }));
              break;
            }
            case "token":
            case "message_replace":
              patchAssistant((message) => ({
                ...message,
                content: applyAssistantStreamEvent(message.content, event),
              }));
              break;
            case "scope": {
              const scope: AmyScope = {
                mode: String(event.mode || "auto"),
                has_kb: Boolean(event.has_kb),
                sources: (event.sources as AmySourceRef[]) || [],
                available: (event.available as AmySourceRef[]) || [],
                excluded:
                  (event.excluded as AmyScope["excluded"]) || [],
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
                  memory_context: (event.items as AmyMemoryContext[]) || [],
                  memory_event_ids: (event.event_ids as string[]) || [],
                },
              }));
              break;
            case "citation":
              patchAssistant((message) => ({
                ...message,
                turn: {
                  ...(message.turn || {}),
                  citations: Array.isArray(event.data) ? (event.data as AmyCitation[]) : [],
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
            case "agent_mode":
            case "agent_run":
            case "tool_call":
            case "tool_result":
            case "interaction":
            case "interaction_closed":
            case "usage": {
              patchAssistant((message) => ({
                ...message,
                turn: applyAgentEvent(message.turn || {}, event),
              }));
              if (event.type === "agent_run" && typeof event.agent_session_id === "string") {
                activeAgentSessionRef.current = event.agent_session_id;
              }
              break;
            }
            case "memory_change": {
              const change: AmyMemoryChange = {
                action: String(event.action || ""),
                message: typeof event.message === "string" ? event.message : undefined,
                changed: Array.isArray(event.changed) ? (event.changed as Array<Record<string, unknown>>) : [],
                superseded: Array.isArray(event.superseded) ? (event.superseded as string[]) : [],
              };
              patchAssistant((message) => ({
                ...message,
                turn: { ...(message.turn || {}), memory_change: change },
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
                    project: (event.project as AmyTaskProposal["project"]) || {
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
      activeAgentSessionRef.current = null;
      setSending(false);
      patchAssistant((message) => ({ ...message, streaming: false }));
      const finalConversationId = conversationIdRef.current;
      queryClient.invalidateQueries({ queryKey: ["amy", "threads"] });
      if (finalConversationId) {
        queryClient.invalidateQueries({ queryKey: ["amy", "messages", finalConversationId] });
        if (finalConversationId !== activeThreadId) updateThreadParam(finalConversationId);
      }
    },
    [
      activeCompanionId,
      activeThreadId,
      attachmentMeta,
      attachments,
      clearAttachments,
      contextRefs,
      conversationId,
      effectiveWorkspaceId,
      memoryMode,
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
  const openScope = () => {
    setScopeDraft(scopeChoice);
    setScopeOpen((value) => !value);
  };
  const createDispatchTask = async (spec: PaTaskSpec) => {
    const task = await paAPI.createTask(spec);
    queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
    const specWorkspaceId =
      typeof spec.project_ref?.workspace_id === "string"
        ? spec.project_ref.workspace_id
        : effectiveWorkspaceId;
    if (specWorkspaceId) {
      queryClient.invalidateQueries({ queryKey: ["pa", "project", specWorkspaceId] });
    }
    return task;
  };

  const appendTaskCard = (taskId: string, spec: PaTaskSpec) => {
    const specWorkspaceId =
      typeof spec.project_ref?.workspace_id === "string"
        ? spec.project_ref.workspace_id
        : effectiveWorkspaceId;
    const targetWorkspace = workspaceOptions.find((item) => item.id === specWorkspaceId);
    mutateMessages((prev) => [
      ...prev,
      {
        key: `local-task-${Date.now()}`,
        role: "assistant",
        content: "",
        turn: {
          kind: "task_proposal",
          status: "done",
          task_id: taskId,
          task_proposal: {
            spec: spec as unknown as Record<string, unknown>,
            project: {
              id: specWorkspaceId || "",
              name: targetWorkspace?.name || activeWorkspace?.name || "",
              root_path: targetWorkspace?.root_path || activeWorkspace?.root_path || "",
            },
          },
        },
      },
    ]);
  };

  const composerDispatchSpec = (options: {
    goal: string;
    includeComposerContext: boolean;
    origin?: Record<string, unknown>;
  }) => {
    if (!activeWorkspace || !effectiveWorkspaceId) throw new Error(t("workspace.none"));
    if (workspaceReadOnly) throw new Error(t("workspace.readOnlyHint"));
    if (options.goal.trim().length === 0) throw new Error(t("workbench.goalRequired"));
    if (quickDispatchMode === "existing_session" && !quickSessionId) {
      throw new Error(t("quickDispatch.needSession"));
    }
    return buildComposerDispatchSpec({
      goal: options.goal,
      workspace: activeWorkspace,
      templateId: selectedTemplateId || undefined,
      contextRefs: options.includeComposerContext ? contextRefs : [],
      attachments: options.includeComposerContext ? attachments : [],
      approvalPolicy: quickPolicy,
      dispatchMode: quickDispatchMode,
      sessionId: quickSessionId || null,
      origin: options.origin,
    });
  };

  const quickDispatch = async () => {
    const text = input.trim();
    if (!text || dispatchBusy || sending) return;
    setDispatchBusy(true);
    setError(null);
    try {
      const spec = composerDispatchSpec({ goal: text, includeComposerContext: true });
      const task = await createDispatchTask(spec);
      appendTaskCard(task.id, spec);
      setInput("");
      clearAttachments();
      setContextRefs([]);
    } catch (err) {
      setError(dispatchErrorMessage(err, t) || t("amy.thread.dispatchFailed"));
    } finally {
      setDispatchBusy(false);
    }
  };

  const dispatchAsTask = async (rawText: string) => {
    const text = rawText.trim();
    if (!text || taskProposeBusy || sending) return;
    setTaskProposeBusy(true);
    setError(null);
    try {
      // 旧消息派发只带消息正文与当前高级设置，不带当前输入区里的引用/附件。
      const spec = composerDispatchSpec({
        goal: text,
        includeComposerContext: false,
        origin: { source: "amy" },
      });
      const task = await createDispatchTask(spec);
      appendTaskCard(task.id, spec);
    } catch (err) {
      setError(dispatchErrorMessage(err, t) || t("amy.thread.dispatchFailed"));
    } finally {
      setTaskProposeBusy(false);
    }
  };

  const startNewThread = (companionId?: string) => {
    const targetCompanion = companionId || activeCompanionId;
    const next = new URLSearchParams(searchParams);
    next.set("thread", "new");
    next.set("companion", targetCompanion);
    next.delete("tab");
    next.delete("task");
    setSearchParams(next, { replace: true });
    setNewCompanionId(targetCompanion);
    setLocalConversationId(null);
    setLocalState(null);
    setError(null);
    setScopeChoice(null);
    setScopeDraft(null);
    setScopeOpen(false);
    setMemoryModeOverride(null);
    setMemoryMenuOpen(false);
  };

  const switchCompanion = (companionId: string) => {
    if (activeThreadId) {
      startNewThread(companionId);
      return;
    }
    setNewCompanionId(companionId);
    const next = new URLSearchParams(searchParams);
    next.set("companion", companionId);
    setSearchParams(next, { replace: true });
  };

  const submit = () => {
    if (!input.trim() || sending) return;
    void send(input);
  };

  const activeTitle =
    amyThreads.find((item) => item.id === activeThreadId)?.title?.trim() ||
    t("amy.thread.title");
  const openProjectPanel = () => {
    const next = new URLSearchParams(searchParams);
    next.set("panel", "project");
    setSearchParams(next, { replace: true });
  };
  const clearComposerRefs = () => {
    setInput("");
    clearAttachments();
    setContextRefs([]);
    setSlashOpen(false);
  };

  return (
    <section
      className="flex h-[calc(100dvh-9rem)] min-h-[26rem] shrink-0 flex-col overflow-hidden rounded-[18px] border border-line-subtle bg-surface shadow-card lg:h-auto lg:min-h-0 lg:flex-1 lg:shrink"
      aria-label={t("amy.thread.title")}
    >
      <header className="relative z-20 shrink-0 border-b border-line-subtle/80 px-4 py-3 md:px-6">
        <div className="mx-auto flex w-full max-w-3xl flex-wrap items-center gap-2">
          <div ref={historyRef} className="relative min-w-0 flex-1">
            <button
              type="button"
              onClick={() => setHistoryOpen((value) => !value)}
              aria-expanded={historyOpen}
              aria-haspopup="listbox"
              className="inline-flex max-w-full items-center gap-1.5 rounded-full py-1 pl-2 pr-2 text-left transition-ui hover:bg-surface-hover"
            >
              <ChatIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
              <span className="min-w-0 truncate text-[13px] font-semibold text-ink">
                {activeTitle}
              </span>
              <ChevronDownIcon
                className={`h-3.5 w-3.5 shrink-0 text-ink-subtle transition-ui ${
                  historyOpen ? "rotate-180" : ""
                }`}
              />
            </button>
            {historyOpen && (
              <div className="absolute left-0 top-full z-30 mt-1.5 w-72 max-w-[calc(100vw-2.5rem)] rounded-[--radius-xl] border border-line bg-surface p-1.5 shadow-pop">
                <p className="px-2 pb-1 pt-1.5 text-[10px] font-medium tracking-wide text-ink-subtle">
                  {t("amy.thread.historyTitle")}
                </p>
                {workspaceThreads.length === 0 ? (
                  <p className="px-2 py-2 text-[11px] text-ink-subtle">
                    {t("amy.thread.emptyTitle", { name: activeCompanionName })}
                  </p>
                ) : (
                  <ul className="max-h-72 space-y-0.5 overflow-y-auto overscroll-contain">
                    {workspaceThreads.map((thread) => {
                      const active = thread.id === activeThreadId;
                      return (
                        <li key={thread.id}>
                          <button
                            type="button"
                            onClick={() => {
                              const next = new URLSearchParams(searchParams);
                              next.set("thread", thread.id);
                              next.delete("tab");
                              next.delete("task");
                              setSearchParams(next, { replace: true });
                              setHistoryOpen(false);
                            }}
                            className={`flex w-full items-center gap-2 rounded-[--radius-md] px-2 py-1.5 text-left text-[12px] transition-ui ${
                              active
                                ? "bg-accent-soft font-medium text-accent-ink"
                                : "text-ink-muted hover:bg-surface-hover hover:text-ink"
                            }`}
                          >
                            <span className="min-w-0 flex-1 truncate">
                              {thread.title || t("amy.thread.new")}
                              <span className="ml-1 text-[10px] text-ink-subtle">
                                · {companionName(thread.companion_id)}
                              </span>
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            )}
          </div>
          {companionChoices.length > 1 && (
            <>
              <span className="hidden shrink-0 sm:block">
                <CompanionAvatar companion={activeCompanion} size="sm" />
              </span>
              <select
                aria-label={t("amy.thread.companionLabel")}
                title={t("amy.thread.companionLabel")}
                value={activeCompanionId}
                onChange={(event) => switchCompanion(event.target.value)}
                className="a-input !w-auto max-w-[8.5rem] shrink-0 !py-1 text-[11px]"
              >
                {companionChoices.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </>
          )}
          <div ref={memoryMenuRef} className="relative shrink-0">
            <button
              type="button"
              onClick={() => setMemoryMenuOpen((value) => !value)}
              aria-expanded={memoryMenuOpen}
              aria-haspopup="menu"
              title={t("amy.thread.memoryMode")}
              className="inline-flex shrink-0 items-center gap-1 rounded-full border border-line-subtle bg-surface px-2.5 py-1 text-[11px] text-ink-muted transition-ui hover:border-line-strong hover:bg-surface-hover hover:text-ink"
            >
              <span className="max-w-[8rem] truncate">
                {t("amy.thread.memoryMode")} ·{" "}
                {t(MEMORY_MODES.find((item) => item.value === memoryMode)?.labelKey ?? "amy.thread.memoryModeAuto")}
              </span>
              <ChevronDownIcon className={`h-3 w-3 text-ink-subtle transition-ui ${memoryMenuOpen ? "rotate-180" : ""}`} />
            </button>
            {memoryMenuOpen && (
              <div
                role="menu"
                className="absolute right-0 top-full z-30 mt-1.5 w-56 rounded-[--radius-xl] border border-line bg-surface p-1.5 shadow-pop"
              >
                <p className="px-2 pb-1 pt-1.5 text-[10px] font-medium tracking-wide text-ink-subtle">
                  {t("amy.thread.memoryMode")}
                </p>
                {MEMORY_MODES.map((item) => (
                  <button
                    key={item.value}
                    type="button"
                    role="menuitemradio"
                    aria-checked={memoryMode === item.value}
                    onClick={() => void chooseMemoryMode(item.value)}
                    className={`flex w-full items-center justify-between gap-2 rounded-[--radius-md] px-2 py-1.5 text-left text-[12px] transition-ui ${
                      memoryMode === item.value
                        ? "bg-accent-soft font-medium text-accent-ink"
                        : "text-ink-muted hover:bg-surface-hover hover:text-ink"
                    }`}
                  >
                    <span>{t(item.labelKey)}</span>
                    {memoryMode === item.value && <CheckIcon className="h-3 w-3 shrink-0" />}
                  </button>
                ))}
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={() => startNewThread()}
            className="inline-flex shrink-0 items-center gap-1 rounded-full border border-line-subtle bg-surface px-2.5 py-1 text-[11px] text-ink-muted transition-ui hover:border-line-strong hover:bg-surface-hover hover:text-ink"
          >
            <PlusIcon className="h-3 w-3" />
            {t("amy.thread.new")}
          </button>
        </div>
      </header>

      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        <div className="mx-auto flex min-h-full w-full max-w-3xl flex-col px-4 py-6 md:px-6">
          {messagesQuery.isLoading && messages.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
          ) : messagesQuery.isError && messages.length === 0 ? (
            <ErrorNotice
              message={t("amy.thread.loadFailed", { msg: (messagesQuery.error as Error).message })}
              onRetry={() => void messagesQuery.refetch()}
            />
          ) : messages.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center px-2 py-10 text-center">
              <CompanionAvatar companion={activeCompanion} size="xl" className="shadow-card" />
              <h3 className="mt-4 text-[16px] font-semibold tracking-tight text-ink">
                {t("amy.thread.emptyTitle", { name: activeCompanionName })}
              </h3>
              <p className="mx-auto mt-1.5 max-w-sm text-[12px] leading-relaxed text-ink-subtle">
                {t("amy.thread.emptyDesc", { name: activeCompanionName })}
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
                      <div className="max-w-[85%]">
                        <p className="whitespace-pre-wrap rounded-[18px] rounded-br-[6px] border border-line-subtle bg-surface-sunken px-4 py-2.5 text-[--text-base] leading-[1.65] text-ink">
                          {message.content}
                        </p>
                        {((message.attachments?.length ?? 0) > 0 ||
                          (message.contextRefs?.length ?? 0) > 0) && (
                          <div className="mt-1.5 flex flex-wrap justify-end gap-1.5">
                            {message.contextRefs?.map((ref, refIndex) => (
                              <span
                                key={`${ref.type}-${refIndex}`}
                                className="inline-flex max-w-full items-center gap-1 rounded-full border border-line-subtle bg-surface px-2 py-0.5 text-[10px] text-ink-muted"
                              >
                                @{ref.label || ref.path || ref.title || ref.type}
                              </span>
                            ))}
                            {message.attachments?.map((item, attIndex) => (
                              <span
                                key={`${item.name}-${attIndex}`}
                                className="inline-flex max-w-full items-center gap-1 rounded-full border border-line-subtle bg-surface px-2 py-0.5 text-[10px] text-ink-muted"
                              >
                                {item.name}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </article>
                  );
                }
                const turn = message.turn || {};
                const priorPrompt = messages
                  .slice(0, index)
                  .reverse()
                  .find((item) => item.role === "user")?.content;
                const noticeKey = turn.scope?.mode === "off" ? null : evidenceNoticeKey(turn);
                const citations = turn.citations || [];
                const kind = turn.kind || "";
                const errorFromTurn = turn.error?.message;
                const memoryChange = turn.memory_change;
                return (
                  <article key={message.key} className="flex items-start gap-3">
                    <CompanionAvatar
                      companion={activeCompanion}
                      size="md"
                      className="mt-0.5"
                    />
                    <div className="min-w-0 flex-1 pt-0.5">
                      <header className="mb-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5">
                        <span className="text-[12px] font-semibold text-ink">
                          {activeCompanionName}
                        </span>
                        <AgentModeBadge turn={turn} />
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
                            ? t("amy.thread.working")
                            : t("amy.thread.noCitationDetected")}
                        </p>
                      )}

                      {memoryChange && (
                        <div className="mt-2 flex flex-wrap items-center gap-2 rounded-[--radius-lg] border border-accent-border/60 bg-accent-soft/50 px-3 py-1.5 text-[11px] text-accent-ink">
                          <EditIcon className="h-3.5 w-3.5" />
                          <span>{memoryChange.message || t("amy.thread.memoryChanged")}</span>
                          <Link to="/amy?tab=memory" className="ml-auto underline">
                            {t("amy.thread.memoryView")}
                          </Link>
                        </div>
                      )}

                      {turn.memory_context && turn.memory_context.length > 0 && (
                        <MemoryContextBlock items={turn.memory_context} />
                      )}
                      {turn.project_context && turn.project_context.projects?.length > 0 && (
                        <ProjectContextBlock
                          context={turn.project_context}
                          onSendMessage={
                            projectParam
                              ? async (text) => {
                                  await paAPI.sendProjectMessage(projectParam, { text });
                                  queryClient.invalidateQueries({
                                    queryKey: ["pa", "project", projectParam],
                                  });
                                }
                              : undefined
                          }
                          onNewTask={
                            projectParam
                              ? () => {
                                  document.getElementById("chat-composer")?.focus();
                                }
                              : undefined
                          }
                        />
                      )}
                      <AgentToolList
                        events={turn.agent_tool_summary}
                        streaming={Boolean(message.streaming && turn.agent_mode === "agent")}
                      />
                      {(turn.agent_interactions ?? []).map((item) => (
                        <AgentInteractionCard
                          key={item.interaction_id}
                          interaction={item}
                          onRespond={async (interactionId, body) => {
                            await respondAmyInteraction(interactionId, body);
                            mutateMessages((prev) =>
                              prev.map((row) =>
                                row.key === message.key
                                  ? {
                                      ...row,
                                      turn: setInteractionStatus(
                                        row.turn || {},
                                        interactionId,
                                        "answered",
                                      ),
                                    }
                                  : row,
                              ),
                            );
                          }}
                        />
                      ))}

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
                          linkedTaskId={turn.task_id}
                          conversationId={conversationId ?? undefined}
                          turnId={turn.turn_id}
                          workspaces={workspaceOptions}
                          allWorkspaces={allWorkspaces}
                          templates={templates}
                          onDispatched={() => {
                            queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
                            if (conversationId) {
                              queryClient.invalidateQueries({
                                queryKey: ["amy", "messages", conversationId],
                              });
                            }
                          }}
                          onOpenExecution={openExecutionTask}
                          onDispatch={(spec) =>
                            createDispatchTask(spec).then((task) => task.id)
                          }
                        />
                      )}

                      {kind !== "memory_proposal" && kind !== "task_proposal" && citations.length > 0 && (
                        <CitationSection citations={citations} onOpen={setActiveCitation} />
                      )}
                      {noticeKey && (
                        <div className="mt-2.5 flex items-center gap-2 rounded-[--radius-lg] bg-surface-sunken/80 px-3 py-2 text-[11px] text-ink-muted">
                          <WarningIcon className="h-3.5 w-3.5 shrink-0 text-warning" />
                          <span className="min-w-0 flex-1">
                            {noticeKey === "amy.thread.evidenceDegraded"
                              ? t(noticeKey, { reason: turn.evidence_reason || "unavailable" })
                              : t(noticeKey)}
                          </span>
                        </div>
                      )}
                      {((turn.scope && turn.scope.mode !== "off") || (!sending && priorPrompt && index === messages.length - 1)) && (
                        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px] text-ink-subtle">
                          {turn.scope && turn.scope.mode !== "off" && (
                            <button
                              type="button"
                              onClick={openScope}
                              className="inline-flex items-center gap-1 text-[11px] text-ink-subtle transition-ui hover:text-ink"
                            >
                              <BookIcon className="h-3.5 w-3.5" />
                              {turn.scope.mode === "explicit"
                                ? t("amy.thread.kbExplicit", { n: turn.scope.sources.length })
                                : t("amy.thread.kbAll", { n: turn.scope.sources.length })}
                            </button>
                          )}
                          {!sending && priorPrompt && index === messages.length - 1 && (
                            <button
                              type="button"
                              disabled={taskProposeBusy}
                              onClick={() => void dispatchAsTask(priorPrompt)}
                              className={MESSAGE_ACTION_CLASS}
                            >
                              {t("amy.thread.dispatchAsTask")}
                            </button>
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
              draft={effectiveScopeDraft}
              setDraft={setScopeDraft}
              excluded={excluded}
              canRetry={!!lastUserMessage}
              onClose={() => setScopeOpen(false)}
              onApply={() => {
                setScopeChoice(effectiveScopeDraft);
                setScopeOpen(false);
                recordAmyMetric("scope_changed", {
                  conversation_id: conversationId ?? undefined,
                  detail: effectiveScopeDraft.mode,
                });
              }}
              onApplyRetry={() => {
                setScopeChoice(effectiveScopeDraft);
                setScopeOpen(false);
                recordAmyMetric("scope_changed", {
                  conversation_id: conversationId ?? undefined,
                  detail: effectiveScopeDraft.mode,
                });
                if (lastUserMessage) void send(lastUserMessage, effectiveScopeDraft);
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
            recordAmyMetric("stop_requested", { conversation_id: conversationId ?? undefined });
            const sid = activeAgentSessionRef.current;
            activeAgentSessionRef.current = null;
            if (sid) {
              void buildAPI.cancel(sid).catch(() => undefined);
            }
            abortRef.current?.abort();
          }}
          placeholder={t("amy.thread.placeholder")}
          onSlash={() => setSlashOpen((value) => !value)}
          onMention={() => {
            setRefsModalOpen(true);
            setSlashOpen(false);
          }}
          onAttachFiles={(files) => void addFiles(files)}
          attachmentsReady={attachments.length > 0}
          attachBusy={uploading > 0}
          attachments={
            <>
              {slashOpen && (
                <div
                  className="mb-1.5 flex flex-wrap items-center gap-1.5 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2 py-1.5"
                  data-testid="amy-slash-menu"
                >
                  <span className="text-[10px] font-medium text-ink-subtle">
                    {t("quickDispatch.slashTitle")}
                  </span>
                  <button
                    type="button"
                    className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]"
                    onClick={() => {
                      setSlashOpen(false);
                      requestOpenSwitcher();
                    }}
                  >
                    {t("quickDispatch.slashWorkspace")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]"
                    onClick={() => {
                      setSlashOpen(false);
                      openProjectPanel();
                    }}
                  >
                    {t("quickDispatch.slashProject")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]"
                    onClick={() => {
                      setSlashOpen(false);
                      setTemplateDialogOpen(true);
                    }}
                  >
                    {t("quickDispatch.slashTemplates")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]"
                    onClick={clearComposerRefs}
                  >
                    {t("quickDispatch.slashClear")}
                  </button>
                </div>
              )}
              {contextRefs.length > 0 && (
                <div className="mb-1.5 flex flex-wrap gap-1.5">
                  {contextRefs.map((ref, index) => (
                    <span
                      key={`${ref.type}-${ref.path || ref.document_id || ref.artifact_id || index}`}
                      className="inline-flex max-w-full items-center gap-1 rounded-[--radius-sm] border border-line-subtle bg-surface-sunken px-1.5 py-0.5 text-[10px] text-ink-muted"
                    >
                      <span className="truncate">@{ref.label || ref.path || ref.title || ref.type}</span>
                      <button
                        type="button"
                        aria-label={t("build.removeRef")}
                        className="shrink-0 text-ink-subtle hover:text-danger"
                        onClick={() =>
                          setContextRefs((current) =>
                            current.filter((_, position) => position !== index),
                          )
                        }
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}
              <AttachmentChips
                items={attachmentMeta}
                uploading={uploading}
                onRemove={removeAttachment}
              />
            </>
          }
          context={
            <>
              <button
                type="button"
                role="switch"
                aria-checked={scopeChoice.mode !== "off"}
                aria-label={t("amy.thread.knowledgeBase")}
                title={t("amy.thread.knowledgeToggleHint")}
                onClick={() => {
                  if (scopeChoice.mode !== "off") {
                    setScopeChoice({ mode: "off", sources: [] });
                    setScopeOpen(false);
                    return;
                  }
                  const next = defaultScopeFromUser(currentUser);
                  const enabled =
                    next.mode !== "off" ? next : { mode: "auto" as const, sources: [] };
                  setScopeChoice(enabled);
                  setScopeDraft(enabled);
                }}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] transition-ui ${
                  scopeChoice.mode === "off"
                    ? "border-line-subtle bg-surface text-ink-muted hover:border-line-strong hover:bg-surface-hover hover:text-ink"
                    : "border-accent-border bg-accent-soft text-accent-ink"
                }`}
              >
                <BookIcon className="h-3.5 w-3.5" />
                <span>{t("amy.thread.knowledgeBase")}</span>
                {scopeChoice.mode === "off" && (
                  <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-ink-subtle/60" />
                )}
              </button>
              {scopeChoice.mode !== "off" && (
                <button
                  type="button"
                  onClick={openScope}
                  aria-haspopup="dialog"
                  className="inline-flex items-center gap-1 rounded-full border border-line-subtle bg-surface px-2.5 py-1 text-[11px] text-ink-muted transition-ui hover:border-line-strong hover:bg-surface-hover hover:text-ink"
                >
                  {scopeChoice.mode === "explicit"
                    ? t("amy.thread.kbExplicit", { n: scopeChoice.sources.length })
                    : t("amy.thread.kbAll", { n: available.length })}
                  <ChevronDownIcon className="h-3 w-3 text-ink-subtle" />
                </button>
              )}
              <button
                type="button"
                disabled={
                  !input.trim() ||
                  sending ||
                  dispatchBusy ||
                  !effectiveWorkspaceId ||
                  workspaceReadOnly
                }
                title={workspaceReadOnly ? t("workspace.readOnlyHint") : undefined}
                onClick={() => void quickDispatch()}
                className="inline-flex items-center gap-1.5 rounded-full border border-accent-border bg-accent-soft px-2.5 py-1 text-[11px] text-accent-ink transition-ui hover:bg-accent-soft-hover disabled:cursor-not-allowed disabled:opacity-50"
                data-testid="amy-quick-dispatch"
              >
                <LayersIcon className="h-3.5 w-3.5" />
                {dispatchBusy ? t("amy.thread.dispatching") : t("amy.thread.dispatchTask")}
              </button>
              <div ref={advancedRef} className="relative">
                <button
                  type="button"
                  aria-expanded={advancedOpen}
                  aria-haspopup="dialog"
                  className="inline-flex items-center gap-1 rounded-full border border-line-subtle bg-surface px-2.5 py-1 text-[11px] text-ink-muted transition-ui hover:border-line-strong hover:bg-surface-hover hover:text-ink"
                  onClick={() => setAdvancedOpen((value) => !value)}
                >
                  <span className="max-w-[10rem] truncate">
                    {t("quickDispatch.more")}
                    {selectedTemplate ? ` · ${templateDisplayName(selectedTemplate, t)}` : ""}
                  </span>
                  <ChevronDownIcon className="h-3 w-3 text-ink-subtle" />
                </button>
                {advancedOpen && (
                  <div
                    role="dialog"
                    aria-label={t("quickDispatch.advancedTitle")}
                    className="absolute left-0 top-full z-50 mt-1 w-72 max-w-[calc(100vw-2rem)] space-y-2.5 rounded-[--radius-xl] border border-line bg-surface p-2.5 shadow-pop"
                  >
                    <p className="text-[11px] font-semibold text-ink">
                      {t("quickDispatch.advancedTitle")}
                    </p>
                    <label className="block text-[10px] text-ink-subtle">
                      {t("quickDispatch.workspace")}
                      <select
                        className="a-input mt-1 !py-1 text-[11px]"
                        value={effectiveWorkspaceId ?? ""}
                        onChange={(event) => setActiveWorkspaceId(event.target.value || null)}
                      >
                        {workspaceOptions.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.name}
                            {item.can_write === false || item.access === "read"
                              ? ` · ${t("workspace.readonly")}`
                              : ""}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="block text-[10px] text-ink-subtle">
                      {t("quickDispatch.template")}
                      <select
                        className="a-input mt-1 !py-1 text-[11px]"
                        value={selectedTemplateId}
                        onChange={(event) => setTemplateId(event.target.value)}
                      >
                        {builtinTemplates.length > 0 && (
                          <optgroup label={t("templates.builtin")}>
                            {builtinTemplates.map((item) => (
                              <option key={item.id} value={item.id}>
                                {templateDisplayName(item, t)}
                              </option>
                            ))}
                          </optgroup>
                        )}
                        {customTemplates.length > 0 && (
                          <optgroup label={t("templates.customGroup")}>
                            {customTemplates.map((item) => (
                              <option key={item.id} value={item.id}>
                                {templateDisplayName(item, t)}
                              </option>
                            ))}
                          </optgroup>
                        )}
                      </select>
                    </label>
                    <label className="block text-[10px] text-ink-subtle">
                      {t("quickDispatch.dispatchMode")}
                      <select
                        className="a-input mt-1 !py-1 text-[11px]"
                        value={quickDispatchMode}
                        onChange={(event) => {
                          setQuickDispatchMode(event.target.value as PaDispatchMode);
                          setQuickSessionId("");
                        }}
                      >
                        {PA_DISPATCH_MODES.map((item) => (
                          <option key={item.id} value={item.id}>
                            {t(item.labelKey as ThreadMsgKey)}
                          </option>
                        ))}
                      </select>
                    </label>
                    {quickDispatchMode === "existing_session" && (
                      <label className="block text-[10px] text-ink-subtle">
                        {t("quickDispatch.session")}
                        <select
                          className="a-input mt-1 !py-1 text-[11px]"
                          value={quickSessionId}
                          onChange={(event) => setQuickSessionId(event.target.value)}
                        >
                          <option value="">{t("quickDispatch.pickSession")}</option>
                          {(sessionsQuery.data?.items ?? [])
                            .filter((item) => item.kind !== "creator")
                            .map((item) => (
                              <option key={item.id} value={item.id}>
                                {(item.title || item.id.slice(0, 8)).slice(0, 40)}
                              </option>
                            ))}
                        </select>
                      </label>
                    )}
                    <label className="block text-[10px] text-ink-subtle">
                      {t("quickDispatch.approval")}
                      <select
                        className="a-input mt-1 !py-1 text-[11px]"
                        value={quickPolicy}
                        onChange={(event) =>
                          setQuickPolicy(event.target.value === "strict" ? "strict" : "standard")
                        }
                      >
                        <option value="standard">{t("workbench.approvalStandard")}</option>
                        <option value="strict">{t("workbench.approvalStrict")}</option>
                      </select>
                    </label>
                    <button
                      type="button"
                      className="a-btn a-btn-outline w-full !py-1 text-[11px]"
                      onClick={() => {
                        setAdvancedOpen(false);
                        setTemplateDialogOpen(true);
                      }}
                    >
                      {t("templates.manage")}
                    </button>
                    <p className="text-[10px] leading-relaxed text-ink-subtle">
                      {t("quickDispatch.advancedHint")}
                    </p>
                  </div>
                )}
              </div>
              {workspaceReadOnly && (
                <span className="inline-flex items-center gap-1 text-[11px] text-warning">
                  <WarningIcon className="h-3.5 w-3.5" />
                  {t("workspace.readOnlyHint")}
                </span>
              )}
              {lastScope?.excluded && lastScope.excluded.length > 0 && scopeChoice.mode !== "off" && (
                <span className="inline-flex items-center gap-1 text-[11px] text-warning">
                  <WarningIcon className="h-3.5 w-3.5" />
                  {t("amy.thread.scopeExcluded", { n: lastScope.excluded.length })}
                </span>
              )}
            </>
          }
        />
      </div>
      <Modal
        open={refsModalOpen}
        onClose={() => setRefsModalOpen(false)}
        title={t("build.refsTitle")}
        description={t("quickDispatch.refsDesc")}
        width="max-w-2xl"
        footer={
          <div className="flex justify-end">
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              onClick={() => setRefsModalOpen(false)}
            >
              {t("build.refsDone")}
            </button>
          </div>
        }
      >
        <div className="space-y-3">
          {contextRefs.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {contextRefs.map((ref, index) => (
                <span
                  key={`modal-${ref.type}-${index}`}
                  className="inline-flex items-center gap-1 rounded-full border border-line-subtle bg-surface-sunken px-2 py-0.5 text-[10px] text-ink-muted"
                >
                  @{ref.label || ref.path || ref.title || ref.type}
                  <button
                    type="button"
                    aria-label={t("build.removeRef")}
                    className="text-ink-subtle hover:text-danger"
                    onClick={() =>
                      setContextRefs((current) =>
                        current.filter((_, position) => position !== index),
                      )
                    }
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}
          <div className="max-h-[45vh] overflow-y-auto pr-1">
            <ContextRefPicker
              workspaceId={effectiveWorkspaceId ?? undefined}
              contextRefs={contextRefs}
              onAdd={(ref) => setContextRefs((current) => mergeContextRef(current, ref))}
              showHeading={false}
            />
          </div>
          <div className="border-t border-line-subtle pt-3">
            <LocalRefsPicker
              contextRefs={contextRefs}
              onAdd={(ref) => setContextRefs((current) => mergeContextRef(current, ref))}
              onRemoveRootRefs={(rootId) =>
                setContextRefs((current) => pruneRootContextRefs(current, rootId))
              }
              canAuthorize={!workspaceReadOnly}
              authorizeHint={t("workspace.readOnlyHint")}
            />
          </div>
        </div>
      </Modal>
      <TaskTemplateDialog
        open={templateDialogOpen}
        onClose={() => setTemplateDialogOpen(false)}
      />
      {activeCitation && (
        <SourceDrawer citation={activeCitation} onClose={() => setActiveCitation(null)} />
      )}
      {executionTaskId && (
        <TaskExecutionDrawer
          taskId={executionTaskId}
          sources={available}
          onClose={closeExecutionTask}
        />
      )}
    </section>
  );
}
