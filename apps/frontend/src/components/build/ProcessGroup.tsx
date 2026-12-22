import { useState } from "react";
import type { BuildEvent } from "../../api/build";
import { useI18n } from "../../i18n/context";
import { eventText, summarizeProcessEvents } from "../../utils/buildTranscript";
import { ChevronDownIcon, Spinner, TerminalIcon } from "../icons";

/** 过程模式下的单条工具参数（沿用旧视图的详情展开形态）。 */
export function ToolCallBody({ event }: { event: BuildEvent }) {
  return (
    <details className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2 text-[11px]">
      <summary className="cursor-pointer text-ink-muted">
        {String(event.data.name ?? "tool")}
      </summary>
      <pre className="mt-1.5 overflow-x-auto whitespace-pre-wrap break-all font-mono text-[10px] text-ink-subtle">
        {String(event.data.arguments ?? "")}
      </pre>
    </details>
  );
}

/** 过程模式下的单条工具结果。 */
export function ToolResultBody({ event }: { event: BuildEvent }) {
  const text = eventText(event);
  return (
    <details className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2 text-[11px]">
      <summary className="cursor-pointer text-ink-muted">
        {text.slice(0, 120) || "…"}
      </summary>
      <pre className="mt-1.5 max-h-72 overflow-auto whitespace-pre-wrap break-all font-mono text-[10px] text-ink-subtle">
        {text.slice(0, 12000)}
      </pre>
    </details>
  );
}

export function ReasoningBlock({
  text,
  live = false,
}: {
  text: string;
  live?: boolean;
}) {
  const { t } = useI18n();
  // 用 React state 控制 <details>，而不是每次轮询重建一个默认折叠的原生节点；
  // live 的思考块默认展开，用户手动收起后不会被下一次增量重新拉开。
  const [open, setOpen] = useState(live);
  return (
    <details
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
      className="mt-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2 text-[11px] text-ink-muted"
    >
      <summary className="cursor-pointer">{t("build.reasoning")}</summary>
      <pre className="mt-1.5 whitespace-pre-wrap break-words font-sans text-[11px] text-ink-subtle">
        {text}
      </pre>
    </details>
  );
}

/**
 * 一段连续的工具调用/结果/压缩摘要合并成一条可折叠「执行过程」。
 * 默认收起：人先看到提问、回答、报错与待确认；需要排查时再展开原始参数与结果。
 */
export function ProcessGroup({
  events,
  running = false,
  liveReasoning,
  defaultOpen = false,
}: {
  events: BuildEvent[];
  running?: boolean;
  liveReasoning?: string;
  defaultOpen?: boolean;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(defaultOpen);
  const summary = summarizeProcessEvents(events);
  const parts: string[] = [];
  if (summary.toolCalls > 0) {
    parts.push(t("build.processToolCalls", { n: summary.toolCalls }));
  }
  if (summary.toolResults > 0) {
    parts.push(t("build.processToolResults", { n: summary.toolResults }));
  }
  if (liveReasoning) parts.push(t("build.processThinking"));
  if (summary.latestTool) {
    parts.push(t("build.processLatest", { name: summary.latestTool }));
  }
  const hasDetails = events.length > 0 || Boolean(liveReasoning);

  return (
    <div className="rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/60">
      <button
        type="button"
        aria-expanded={open}
        disabled={!hasDetails}
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-2 rounded-[--radius-lg] px-3 py-2 text-left transition-colors enabled:hover:bg-surface-hover disabled:cursor-default"
      >
        {running ? (
          <Spinner className="h-3.5 w-3.5 shrink-0 text-accent" />
        ) : (
          <TerminalIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
        )}
        <span className="shrink-0 text-[11px] font-medium text-ink-muted">
          {running ? t("build.processRunning") : t("build.process")}
        </span>
        {parts.length > 0 ? (
          <span className="min-w-0 truncate text-[11px] text-ink-subtle">
            {parts.join(" · ")}
          </span>
        ) : null}
        {hasDetails ? (
          <ChevronDownIcon
            className={`ml-auto h-3.5 w-3.5 shrink-0 text-ink-subtle transition-transform ${
              open ? "rotate-180" : ""
            }`}
          />
        ) : null}
      </button>
      {open && hasDetails ? (
        <div className="space-y-2 border-t border-line-subtle px-3 py-2">
          {events.map((event, index) => {
            if (event.type === "tool/call") {
              return (
                <details
                  key={event.seq ?? index}
                  className="rounded-[--radius-md] border border-line-subtle bg-surface px-3 py-2 text-[11px]"
                >
                  <summary className="cursor-pointer text-ink-muted">
                    {t("build.toolCall")} · {String(event.data.name ?? "tool")}
                  </summary>
                  <pre className="mt-1.5 overflow-x-auto whitespace-pre-wrap break-all font-mono text-[10px] text-ink-subtle">
                    {String(event.data.arguments ?? "")}
                  </pre>
                </details>
              );
            }
            if (event.type === "tool/result") {
              if (!eventText(event).trim()) return null;
              return <ToolResultBody key={event.seq ?? index} event={event} />;
            }
            if (event.type === "compaction/summary") {
              const text = eventText(event);
              return text.trim() ? (
                <p
                  key={event.seq ?? index}
                  className="whitespace-pre-wrap rounded-[--radius-md] border border-line-subtle bg-surface px-3 py-2 text-[11px] text-ink-muted"
                >
                  {text}
                </p>
              ) : null;
            }
            return null;
          })}
          {liveReasoning ? <ReasoningBlock text={liveReasoning} live /> : null}
        </div>
      ) : null}
    </div>
  );
}
