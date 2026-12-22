// src/utils/buildTranscript.ts
// Build 事件 → 人类可读转录的纯逻辑：工具/推理归入「执行过程」，对话视图不再逐条铺开原始日志。
import type { BuildEvent } from "../api/build";

export function eventText(event: BuildEvent): string {
  const data = event.data || {};
  if (typeof data.text === "string") return data.text;
  const message = data.message;
  if (message && typeof message === "object") {
    const content = (message as Record<string, unknown>).content;
    if (Array.isArray(content)) {
      return content
        .map((block) =>
          block &&
          typeof block === "object" &&
          typeof (block as Record<string, unknown>).text === "string"
            ? String((block as Record<string, unknown>).text)
            : "",
        )
        .join("");
    }
  }
  return "";
}

/** 这些事件属于机器过程，不是人要对的话；对话视图里合并进可折叠的 ProcessGroup。 */
export function isProcessEvent(event: BuildEvent): boolean {
  return (
    event.type === "tool/call" ||
    event.type === "tool/result" ||
    event.type === "compaction/summary"
  );
}

export interface ProcessSummary {
  toolCalls: number;
  toolResults: number;
  latestTool: string | null;
}

export function summarizeProcessEvents(events: BuildEvent[]): ProcessSummary {
  let toolCalls = 0;
  let toolResults = 0;
  let latestTool: string | null = null;
  for (const event of events) {
    if (event.type === "tool/call") {
      toolCalls += 1;
      const name = event.data?.name;
      if (typeof name === "string" && name.trim()) latestTool = name;
    } else if (event.type === "tool/result" && eventText(event).trim()) {
      toolResults += 1;
    }
  }
  return { toolCalls, toolResults, latestTool };
}
