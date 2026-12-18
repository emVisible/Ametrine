// src/pages/RAGChat.tsx
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { buildCrossBaseSources, streamChat, streamRAG } from "../api/chat";
import { conversationAPI, type StoredMessage } from "../api/converstion";
import { attachmentMeta, type UploadedAttachment } from "../api/attachments";
import { type HistoryMessage } from "../stores/sessionStore";
import useSessionStore from "../stores/sessionStore";
import {
  beginStream,
  endStream,
  failStream,
  stopStream,
} from "../stores/streamStore";
import { useSessionMessages } from "../hooks/useSessionMessages";
import { useQuery } from "@tanstack/react-query";
import { useAllCollections, useDatabases } from "../hooks/queries";
import { useI18n } from "../i18n/context";
import { useCurrentUser } from "../hooks/useAuth";
import VoiceInput from "../components/VoiceInput";
import { AttachmentChips } from "../components/attachments";
import { attachmentPayload, useChatAttachments } from "../hooks/useChatAttachments";
import {
  EmptyState,
  ErrorNotice,
  MessageList,
  Composer,
  type ChatMessage,
} from "../components/chat";
import { Select, StatusBadge, Toggle } from "../components/ui";
import { InferenceModeBar } from "../components/InferenceModeBadge";
import ScopePicker from "../components/ScopePicker";
import type { KbCollection } from "../types/knowledge";
import { isIslaUnifiedEntryEnabled } from "../utils/islaFeature";
import {
  ChatIcon,
  FileIcon,
  InfoIcon,
  QuoteIcon,
  SearchIcon,
  WarningIcon,
} from "../components/icons";

interface Reference {
  title: string;
  document_id?: string;
  uploader?: string;
  source?: string;
  created_at?: string;
  relevance_score?: number;
  chunk_id?: number;
  /** 跨库检索时后端给的来源知识库 —— 两个库里同名的文档必须分得开 */
  database_name?: string;
  collection_name?: string;
}

interface RagMessage extends HistoryMessage {
  references?: Reference[];
}

/**
 * 引用面板。后端当前只回传 {title, uploader, source, created_at, relevance_score, chunk_id}，
 * 不含 document_id / 页码，所以这里只能做只读展示，不能承诺点击回溯到原文位置。
 */
function ReferencePanel({ refs }: { refs: Reference[] }) {
  const { t } = useI18n();

  const scoreTone = (score: number) =>
    score >= 0.6
      ? { label: t("rag.high"), bar: "bg-accent", text: "text-accent-ink" }
      : score >= 0.3
        ? { label: t("rag.mid"), bar: "bg-ink-subtle", text: "text-ink-muted" }
        : { label: t("rag.low"), bar: "bg-warning", text: "text-warning" };

  return (
    <section className="a-card mt-3 overflow-hidden">
      <header className="flex items-center gap-2 border-b border-line-subtle bg-surface-sunken px-3 py-2">
        <QuoteIcon className="h-3.5 w-3.5 text-ink-subtle" />
        <h3 className="a-section-title">{t("chat.references")}</h3>
        <span className="a-badge ml-auto border-line bg-surface text-ink-muted tnum">
          {refs.length}
        </span>
      </header>
      <ol className="divide-y divide-line-subtle" aria-label={t("rag.refList")}>
        {refs.map((ref, i) => {
          const score = ref.relevance_score ?? 0;
          const tone = scoreTone(score);
          return (
            <li key={i} className="px-3 py-2.5">
              <div className="flex items-start gap-2.5">
                <span
                  aria-hidden
                  className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-[--radius-xs] border border-line bg-surface text-[10px] font-medium text-ink-muted tnum"
                >
                  {i + 1}
                </span>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[--text-sm] font-medium text-ink">
                    <span className="sr-only">
                      {t("rag.refN", { n: i + 1 })}
                    </span>
                    {ref.title || t("rag.untitled")}
                  </p>
                  <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-ink-subtle">
                    {ref.uploader && <span>{ref.uploader}</span>}
                    {ref.created_at && (
                      <>
                        <span aria-hidden>·</span>
                        <span className="tnum">{ref.created_at.slice(0, 10)}</span>
                      </>
                    )}
                    {ref.chunk_id != null && (
                      <>
                        <span aria-hidden>·</span>
                        <span className="tnum">{t("rag.chunk", { n: ref.chunk_id })}</span>
                      </>
                    )}
                  </p>
                  {!ref.document_id && (
                    <p className="mt-1 text-[10px] text-ink-subtle">
                      {t("isla.thread.sourceNoLocator")}
                    </p>
                  )}
                  {ref.source && (
                    // 后端只给文件来源、不给命中片段，所以这里不能排成「引用原文」的样子
                    <p className="mt-1.5 flex items-center gap-1.5 text-[11px] text-ink-subtle">
                      <FileIcon className="h-3 w-3 shrink-0" aria-hidden />
                      <span className="min-w-0 truncate" title={ref.source}>
                        {ref.database_name ? `${ref.database_name} · ` : ""}
                        {ref.source}
                      </span>
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 flex-col items-end gap-1">
                  {score > 0 && (
                    <>
                      <span className={`text-[11px] font-medium tnum ${tone.text}`}>
                        {(score * 100).toFixed(0)}%
                      </span>
                      <StatusBadge
                        tone={score >= 0.6 ? "accent" : score >= 0.3 ? "neutral" : "warning"}
                      >
                        {tone.label}
                      </StatusBadge>
                    </>
                  )}
                </div>
              </div>
              {score > 0 && (
                <div className="ml-6.5 mt-2 h-[3px] overflow-hidden rounded-full bg-surface-sunken">
                  <div
                    className={`h-full rounded-full ${tone.bar}`}
                    style={{ width: `${Math.min(score, 1) * 100}%` }}
                  />
                </div>
              )}
              {score > 0 && score < 0.3 && (
                <p className="ml-6.5 mt-1.5 flex items-center gap-1.5 text-[11px] text-warning">
                  <WarningIcon className="h-3 w-3 shrink-0" />
                  {t("rag.lowNote")}
                </p>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

/** 回答没有引用任何分块时的说明：不让用户面对一段「看起来像有据、其实无据」的文字。 */
function NoReferenceNote() {
  const { t } = useI18n();
  return (
    <p className="mt-3 flex items-start gap-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2 text-[11px] leading-relaxed text-ink-muted">
      <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-subtle" />
      {t("chat.noReference")}
    </p>
  );
}

interface RagScope {
  databaseName: string;
  collectionName: string;
  sources?: { database_name: string; collection_name: string }[];
  rerank: boolean;
  topK: number;
}

interface LastRun {
  retrieval: boolean;
  scope: RagScope | null;
  attachments: UploadedAttachment[];
}


const RETRIEVAL_PREF = "ametrine.retrieval-enabled";

export default function RAGChatPage() {
  const { t } = useI18n();
  const legacyReadOnly = isIslaUnifiedEntryEnabled();
  const [input, setInput] = useState("");
  // 对话与检索合并后的唯一开关：关掉就是不检索知识库的普通对话。
  // 记住上次选择，避免每次进入页面都要重新拨一次。
  const [retrievalEnabled, setRetrievalEnabled] = useState(() => {
    try {
      return window.localStorage.getItem(RETRIEVAL_PREF) !== "0";
    } catch {
      return true;
    }
  });
  const {
    attachments,
    uploading,
    addFiles,
    removeAttachment,
    clearAttachments,
  } = useChatAttachments();
  const setRetrieval = useCallback((value: boolean) => {
    setRetrievalEnabled(value);
    try {
      window.localStorage.setItem(RETRIEVAL_PREF, value ? "1" : "0");
    } catch {
      // 隐私模式下 localStorage 会抛；开关本身仍然生效
    }
  }, []);
  const [rerankChoice, setRerankChoice] = useState<boolean | null>(null);
  const { data: currentUser } = useCurrentUser();
  const rerankBound = Boolean(currentUser?.inference_models?.rerank?.model);
  const enableRerank = rerankChoice ?? rerankBound;
  const [topK, setTopK] = useState(10);
  const [selectedDbId, setSelectedDbId] = useState<number | null>(null);
  const [selectedColId, setSelectedColId] = useState<number | null>(null);

  const {
    messages,
    sessionId,
    streaming,
    error,
    ensureSession,
    clearError,
    setMessages,
  } = useSessionMessages<RagMessage>("rag");

  const { data: databases } = useDatabases();
  const { data: allCollections, isLoading: collectionsLoading } =
    useAllCollections();
  // 一次性取回后本地分组：级联选择器 hover 时不能再等请求
  const collectionsByDb = useMemo(() => {
    const map = new Map<number, KbCollection[]>();
    for (const c of allCollections ?? []) {
      const key = c.database_id ?? 0;
      const list = map.get(key);
      if (list) list.push(c);
      else map.set(key, [c]);
    }
    return map;
  }, [allCollections]);

  const selectedDb = databases?.find((db) => db.id === selectedDbId);
  const selectedCol =
    selectedDbId == null || selectedColId == null
      ? undefined
      : (collectionsByDb.get(selectedDbId) ?? []).find(
          (c: KbCollection) => c.id === selectedColId,
        );

  // 跨库检索：一次提问打到「这个用户可读的全部 (库, 集合)」。
  // 刻意只做这一键选项，没做权重滑杆 —— 多路 + RRF 之后再加权重就是第三个可调参数，
  // 而用户真正的问题是「我不必先猜这答案在哪个库」。
  const [crossBase, setCrossBase] = useState(false);
  const activeSources = useMemo(
    () => buildCrossBaseSources(databases ?? [], collectionsByDb),
    [databases, collectionsByDb],
  );
  // 只有一路可选时这个开关没有意义（后端会退回标量路径），就别在界面上摆一个假控件
  const crossBaseAvailable = activeSources !== undefined;

  const { data: remoteMessages } = useQuery({
    queryKey: ["messages", sessionId],
    queryFn: () => conversationAPI.getMessages(sessionId!),
    enabled: !!sessionId,
  });

  // 本地 store 为空时从后端回灌，并把 meta.references 一并恢复成引用面板的数据。
  // 按会话 id 记录「回灌过哪一条」，否则切到第二个会话时 ref 仍为 true，永远拿不到历史。
  const restoredFor = useRef<string | null>(null);
  useEffect(() => {
    if (
      !sessionId ||
      restoredFor.current === sessionId ||
      messages.length > 0 ||
      !remoteMessages?.length
    )
      return;
    restoredFor.current = sessionId;
    setMessages(
      remoteMessages.map((m: StoredMessage) => ({
        role: m.role,
        content: m.content,
        date: m.created_at,
        references: (m.meta?.references as Reference[]) ?? undefined,
        attachments: m.meta?.attachments ?? undefined,
      })),
    );
  }, [remoteMessages, messages.length, sessionId, setMessages]);

  const stop = useCallback(() => {
    if (!sessionId) return;
    useSessionStore.getState().discardEmptyTurn(sessionId);
    stopStream(sessionId);
  }, [sessionId]);

  // 记住最近一次发出的模式与范围：失败后点「重试」沿用同一条路径，
  // 不会因为用户此刻拨了检索开关或改了选择器而发到另一个模式。
  const lastRun = useRef<LastRun | null>(null);

  const runTurn = useCallback(async (inputPrompt: string, retryRun?: LastRun) => {
    const retrieval = retryRun ? retryRun.retrieval : retrievalEnabled;
    const attachmentsToUse = retryRun ? retryRun.attachments : attachments;
    let scopeToUse: RagScope | null = null;
    if (retrieval) {
      if (retryRun?.scope) {
        scopeToUse = retryRun.scope;
      } else {
        if (!selectedDb || !selectedCol) return;
        scopeToUse = {
          databaseName: selectedDb.name,
          collectionName: selectedCol.name,
          // 跨库时后端按 sources 走多路召回；没勾选就是 undefined → 走原来的单库标量路径
          sources: crossBase ? activeSources : undefined,
          rerank: enableRerank,
          topK,
        };
      }
    }

    // 与 Chat 页一致：会话在发送这一刻才建，访问 /rag 不再凭空写库
    const id = await ensureSession();
    if (!id) return;

    const controller = beginStream(id);
    if (!controller) return;

    let prompt = inputPrompt;
    let history: HistoryMessage[];
    if (retryRun) {
      const turn = useSessionStore.getState().retryTurn(id);
      if (!turn) {
        endStream(id);
        return;
      }
      prompt = turn.prompt;
      history = turn.history;
    } else {
      history = useSessionStore.getState().beginTurn(
        id,
        prompt,
        attachmentsToUse.map(({ name, kind, mime_type, size, truncated, text }) => ({
          name,
          kind,
          mime_type,
          size,
          truncated,
          text,
        })),
      );
      setInput("");
      clearAttachments();
    }
    lastRun.current = { retrieval, scope: scopeToUse, attachments: attachmentsToUse };
    clearError();

    // 对话模式：仍走 /llm/chat。它不需要 Milvus，附件和普通消息都能用；
    // 检索模式的引用/检索会话号落库逻辑保留在下面各自的路径里。
    if (!retrieval) {
      if (!retryRun) {
        conversationAPI
          .addMessage(id, "user", prompt, {
            ...(attachmentsToUse.length
              ? { attachments: attachmentMeta(attachmentsToUse) }
              : {}),
          })
          .catch(() => {});
      }
      void streamChat(
        {
          prompt,
          chat_history: history,
          session_id: id,
          attachments: attachmentPayload(attachmentsToUse),
        },
        (token) => useSessionStore.getState().appendToken(id, token),
        () => {
          const last = useSessionStore
            .getState()
            .sessions.find((session) => session.id === id)
            ?.messages.at(-1);
          if (last?.role === "assistant" && last.content) {
            conversationAPI.addMessage(id, "assistant", last.content).catch(() => {});
          }
          endStream(id);
        },
        (err) => {
          useSessionStore.getState().discardEmptyTurn(id);
          conversationAPI
            .addMessage(id, "assistant", "", { error: err.name || "StreamError" })
            .catch(() => {});
          failStream(id, err.message);
        },
        controller.signal,
      );
      return;
    }

    const scope = scopeToUse as RagScope;
    if (!retryRun) {
      // 检索模式仍走 /llm/rag：引用与检索会话号要跟着消息落库。
      conversationAPI
        .addMessage(id, "user", prompt, {
          ...(attachmentsToUse.length
            ? { attachments: attachmentMeta(attachmentsToUse) }
            : {}),
        })
        .catch(() => {});
    }

    void streamRAG(
      {
        prompt,
        chat_history: history,
        session_id: id,
        database_name: scope.databaseName,
        collection_name: scope.collectionName,
        sources: scope.sources,
        rerank: scope.rerank,
        top_k: scope.topK,
        attachments: attachmentPayload(attachmentsToUse),
      },
      (token) => useSessionStore.getState().appendToken(id, token),
      (refs, retrievalSession) => {
        const references = (refs as Reference[]) || [];
        useSessionStore.getState().patchLast(id, { references });
        const last = useSessionStore
          .getState()
          .sessions.find((s) => s.id === id)
          ?.messages.at(-1);
        if (last?.role === "assistant" && last.content) {
          // 引用写进 message.meta：答案的可核对部分从此跟着消息走，
          // 不再受 Redis TTL 与浏览器缓存的摆布。
          conversationAPI
            .addMessage(
              id,
              "assistant",
              last.content,
              {
                references,
                database_name: scope.databaseName,
                collection_name: scope.collectionName,
              },
              retrievalSession,
            )
            .then((saved) => {
              if (saved?.id) {
                useSessionStore.getState().patchLast(id, { serverId: saved.id });
              }
            })
            .catch(() => {});
        }
        endStream(id);
      },
      (err) => {
        useSessionStore.getState().discardEmptyTurn(id);
        // 失败也要留痕：正文为空 + meta.error 会让服务端把它记成 status='failed'。
        conversationAPI
          .addMessage(id, "assistant", "", {
            error: err?.name || "StreamError",
            references: [],
            database_name: scope.databaseName,
            collection_name: scope.collectionName,
          })
          .catch(() => {});
        failStream(id, err.message);
      },
      controller.signal,
    );
  }, [
    retrievalEnabled,
    selectedDb,
    selectedCol,
    activeSources,
    ensureSession,
    clearError,
    enableRerank,
    topK,
    crossBase,
    attachments,
    clearAttachments,
  ]);

  const handleSubmit = useCallback(() => {
    if (streaming) return;
    const prompt = input.trim() || (attachments.length ? t("chat.attachmentOnlyPrompt") : "");
    if (!prompt) return;
    void runTurn(prompt);
  }, [attachments.length, input, streaming, runTurn, t]);

  const handleRetry = useCallback(() => {
    const run = lastRun.current;
    if (!run) return;
    void runTurn("", run);
  }, [runTurn]);

  const view: ChatMessage[] = messages.map((m, i) => {
    const isStreaming =
      m.role === "assistant" && streaming && i === messages.length - 1;
    return {
      role: m.role,
      content: m.content,
      streaming: isStreaming,
      // 用户消息的附件 chips 与 assistant 的引用面板都挂在同一条消息栅格下。
      footer:
        m.role === "user" && m.attachments?.length
          ? <AttachmentChips items={m.attachments} compact />
          : m.role === "assistant" && !isStreaming
            ? m.references?.length
              ? <ReferencePanel refs={m.references} />
              : Array.isArray(m.references)
                ? <NoReferenceNote />
                : undefined
            : undefined,
    };
  });

  const scopeReady = !retrievalEnabled || (!!selectedDb && !!selectedCol);

  return (
    <div className="flex h-full flex-col bg-canvas">
      <InferenceModeBar />
      <MessageList
        messages={view}
        banner={
          error ? <ErrorNotice message={error} onRetry={handleRetry} /> : undefined
        }
        empty={
          <EmptyState
            icon={retrievalEnabled ? SearchIcon : ChatIcon}
            title={retrievalEnabled ? t("chat.emptyRagTitle") : t("chat.emptyChatTitle")}
            description={
              !retrievalEnabled
                ? t("chat.emptyChatDesc")
                : !selectedDbId
                  ? t("chat.emptyRagDesc")
                  : !selectedColId
                    ? t("chat.emptyRagCol")
                    : t("rag.emptyReady")
            }
            aside={
              <p className="text-[11px] text-ink-subtle">{t("chat.enterHint")}</p>
            }
          />
        }
      />

      {/* 检索范围、重排序与发送都排在输入框的同一条 band 里：
          横向空间本来就有，不必再叠一层工具行把正文顶高 */}
      {legacyReadOnly ? (
        <div className="border-t border-line bg-surface px-4 py-3 text-center text-[11px] text-ink-subtle">
          {t("isla.thread.legacyBanner")}{" "}
          <Link to="/isla" className="text-accent-ink hover:underline">
            {t("isla.thread.openUnified")}
          </Link>
        </div>
      ) : (
      <Composer
        value={input}
        onChange={setInput}
        onSubmit={handleSubmit}
        onStop={stop}
        busy={streaming}
        disabled={retrievalEnabled && !scopeReady}
        attachments={
          <AttachmentChips
            items={attachments}
            uploading={uploading}
            onRemove={removeAttachment}
          />
        }
        attachmentsReady={attachments.length > 0}
        onAttachFiles={(files) => void addFiles(files)}
        attachBusy={uploading > 0}
        placeholder={
          !retrievalEnabled
            ? t("chat.placeholder")
            : scopeReady
              ? t("chat.ragPlaceholder")
              : t("chat.needScope")
        }
        context={
          <>
            {/* 对话/检索合并后的唯一模式开关：关掉就不检索知识库。 */}
            <Toggle
              checked={retrievalEnabled}
              onChange={setRetrieval}
              label={t("chat.retrievalToggle")}
            />
            {retrievalEnabled ? (
              <>
                {/* 级联选择：hover 到知识库就在右列展开它的集合，点集合一次完成选择。 */}
                <ScopePicker
                  databases={databases ?? []}
                  collectionsByDb={collectionsByDb}
                  dbId={selectedDbId}
                  colId={selectedColId}
                  loading={collectionsLoading}
                  onChange={(dbId, colId) => {
                    setSelectedDbId(dbId);
                    // 换库必然使已选集合失效；点集合时才会带上 colId
                    setSelectedColId(colId);
                  }}
                />
                <span className="hidden items-center gap-2 xl:flex">
                  {/* 开关的可见性由「有没有第二路可选」决定：只有一路时它是装饰，而装饰就是谎话 */}
                  {crossBaseAvailable && (
                    <Toggle
                      checked={crossBase}
                      onChange={setCrossBase}
                      label={t("chat.crossBase")}
                    />
                  )}
                  <Toggle
                    checked={enableRerank}
                    onChange={setRerankChoice}
                    label={t("chat.rerank")}
                  />
                  <Select
                    aria-label={t("chat.topK")}
                    value={topK}
                    onChange={(v) => setTopK(Number(v))}
                    className="!w-auto !py-1 text-[11px]"
                    panelClassName="w-32"
                    options={[5, 10, 20, 30].map((n) => ({ value: n, label: String(n) }))}
                  />
                </span>
              </>
            ) : (
              <span className="text-[11px] text-ink-subtle">{t("chat.chatModeHint")}</span>
            )}
          </>
        }
        right={
          <VoiceInput
            onResult={(text) =>
              setInput((prev) => (prev ? `${prev} ${text}` : text))
            }
            disabled={streaming}
          />
        }
      />
      )}
    </div>
  );
}
