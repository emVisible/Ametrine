// src/utils/buildContext.ts
// Build 上下文读数和 / 命令解析。
import type { BuildContextRef, BuildEvent, BuildRefCandidates } from "../api/build";

export interface ContextUsage {
  used: number;
  window: number;
  model: string;
  percent: number;
}

function tokenNumber(value: unknown): number | null {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

function promptTokensFromUsage(record: Record<string, unknown>): number | null {
  // Anthropic 风格（snake）：input_tokens 只计未命中缓存的部分，cache_* 另计。
  const anthropicCacheRead =
    tokenNumber(record.cache_read_input_tokens) ??
    tokenNumber(record.cache_read_tokens) ??
    tokenNumber(record.cacheReadTokens);
  const anthropicCacheWrite =
    tokenNumber(record.cache_creation_input_tokens) ??
    tokenNumber(record.cache_write_tokens) ??
    tokenNumber(record.cacheWriteTokens);
  if (
    record.cache_read_input_tokens !== undefined ||
    record.cache_creation_input_tokens !== undefined
  ) {
    const base =
      tokenNumber(record.input_tokens) ?? tokenNumber(record.inputTokens) ?? 0;
    return base + (anthropicCacheRead ?? 0) + (anthropicCacheWrite ?? 0);
  }
  // OpenAI 风格：prompt_tokens / input_tokens 已是完整输入（含缓存命中）。
  const fullPrompt =
    tokenNumber(record.prompt_tokens) ?? tokenNumber(record.input_tokens);
  if (fullPrompt != null) return fullPrompt;
  // dsh / pi-ai 风格：inputTokens 只计未命中缓存的部分，cacheReadTokens/cacheWriteTokens
  // 是同一请求前缀的其余输入；只看 inputTokens 会把 ~896k 上下文误报成 1.5k。
  const input = tokenNumber(record.inputTokens);
  if (input != null) {
    const cacheRead =
      tokenNumber(record.cacheReadTokens) ??
      tokenNumber(record.cache_read_input_tokens) ??
      tokenNumber(record.cache_read_tokens) ??
      0;
    const cacheWrite =
      tokenNumber(record.cacheWriteTokens) ??
      tokenNumber(record.cache_creation_input_tokens) ??
      tokenNumber(record.cache_write_tokens) ??
      0;
    return input + cacheRead + cacheWrite;
  }
  return tokenNumber(record.totalTokens) ?? tokenNumber(record.total_tokens);
}

export function latestContextUsage(
  events: BuildEvent[],
  model: string,
  window: number,
): ContextUsage | null {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const event = events[i];
    if (!event || event.type !== "assistant/message") continue;
    const usage = event.data?.usage;
    if (!usage || typeof usage !== "object") continue;
    const record = usage as Record<string, unknown>;
    let used = promptTokensFromUsage(record);
    if (used == null) continue;
    // /compact 之后，压缩事件记录了被替换掉的历史 token 数；在下一次模型调用
    // 产生新的 usage 之前，用它扣减上一次的 inputTokens，避免状态栏一直显示压缩前的大小。
    for (let j = i + 1; j < events.length; j += 1) {
      const next = events[j];
      if (!next || next.type !== "compaction/summary") continue;
      const shadowed =
        tokenNumber(next.data?.shadowedTokenCount) ??
        tokenNumber(next.data?.shadowed_tokens);
      if (shadowed != null) used = Math.max(0, used - shadowed);
    }
    const safeWindow = window > 0 ? window : 0;
    return {
      used,
      window: safeWindow,
      model,
      percent: safeWindow > 0 ? Math.min(100, Math.round((used / safeWindow) * 100)) : 0,
    };
  }
  return null;
}

export const ALLOWED_SLASH_COMMANDS = ["/compact", "/plan", "/goal"] as const;

export function slashCommandOf(text: string): string | null {
  const trimmed = text.trim();
  if (trimmed === "/compact") return trimmed;
  for (const command of ["/plan", "/goal"] as const) {
    if (trimmed === command || trimmed.startsWith(`${command} `)) return trimmed;
  }
  return null;
}

export function contextRefLabel(ref: BuildContextRef): string {
  if (ref.label) return ref.label;
  if (ref.type === "kb_database") return ref.name || "知识库";
  if (ref.type === "kb_collection") {
    return `${ref.database_name || ""}/${ref.collection_name || ref.name || ""}`;
  }
  if (ref.type === "kb_document") return ref.title || ref.document_id || "文档";
  if (ref.type === "build_artifact") return ref.path || ref.artifact_id || "产物";
  if (ref.type === "build_session") return `会话 ${ref.session_id || ""}`;
  if (ref.type === "personal_quote") {
    return ref.label || (ref.event_id ? `个人原话 ${ref.event_id}` : "个人原话");
  }
  if (ref.type === "memory_item") {
    return ref.label || (ref.memory_id ? `记忆 ${ref.memory_id}` : "记忆");
  }
  if (ref.type === "local_file") return ref.path ? `本地文件 ${ref.path}` : "本地文件";
  if (ref.type === "local_dir") return ref.path ? `本地文件夹 ${ref.path}` : "本地文件夹";
  if (ref.type === "workspace_file") {
    return ref.path ? `工作区文件 ${ref.path}` : "工作区文件";
  }
  return ref.type;
}

function localRefKey(ref: BuildContextRef): string {
  return `${ref.type}:${ref.root_id || ""}:${ref.path || ""}`;
}

export function contextRefSecondary(ref: BuildContextRef): string {
  if (ref.description) return ref.description;
  if (ref.type === "kb_collection") {
    return `${ref.database_name || ""}/${ref.collection_name || ""}`;
  }
  if (ref.type === "kb_document" || ref.type === "doc") {
    return `${ref.database_name || ""}/${ref.collection_name || ""}`;
  }
  if (ref.type === "build_artifact") return ref.path || "";
  if (ref.type === "workspace_file") return ref.path || "";
  return "";
}

export function candidateRefs(data?: BuildRefCandidates): BuildContextRef[] {
  if (!data) return [];
  return [
    ...(data.workspace_files ?? []).map((item) => ({
      type: "workspace_file" as const,
      workspace_id: item.workspace_id,
      path: item.path,
      title: item.title,
      label: `工作区文件 ${item.path}`,
    })),
    ...data.databases.map((item) => ({
      type: "kb_database" as const,
      name: item.name,
      description: item.description,
      label: item.label,
    })),
    ...data.collections.map((item) => ({
      type: "kb_collection" as const,
      database_name: item.database_name,
      collection_name: item.collection_name,
      description: item.description,
      label: item.label,
    })),
    ...data.documents.map((item) => ({
      type: "kb_document" as const,
      document_id: item.document_id,
      database_name: item.database_name,
      collection_name: item.collection_name,
      title: item.title,
      description: `${item.database_name}/${item.collection_name}`,
      label: item.label,
    })),
    ...data.artifacts.map((item) => ({
      type: "build_artifact" as const,
      artifact_id: item.artifact_id,
      path: item.path,
      title: item.title,
      session_id: item.session_id,
      label: item.label,
    })),
  ];
}

export function contextRefKey(ref: BuildContextRef): string {
  if (ref.type === "kb_database") return `kb_database:${ref.name || ""}`;
  if (ref.type === "kb_collection") {
    return `kb_collection:${ref.database_name || ""}/${ref.collection_name || ""}`;
  }
  if (ref.type === "kb_document") return `kb_document:${ref.document_id || ""}`;
  if (ref.type === "build_artifact") {
    return `build_artifact:${ref.artifact_id || ref.path || ""}`;
  }
  if (ref.type === "build_session") return `build_session:${ref.session_id || ""}`;
  if (ref.type === "personal_quote") {
    return `personal_quote:${ref.event_id || ref.label || ""}`;
  }
  if (ref.type === "memory_item") {
    return `memory_item:${ref.memory_id || ref.label || ""}`;
  }
  if (ref.type === "local_file" || ref.type === "local_dir") return localRefKey(ref);
  if (ref.type === "workspace_file") {
    return `workspace_file:${ref.workspace_id || ""}:${ref.path || ""}`;
  }
  return `${ref.type}:${ref.label || ""}`;
}

export function mergeContextRef(
  refs: BuildContextRef[],
  next: BuildContextRef,
): BuildContextRef[] {
  const key = contextRefKey(next);
  if (refs.some((item) => contextRefKey(item) === key)) return refs;
  return [...refs, next];
}

export function removeContextRef(
  refs: BuildContextRef[],
  target: BuildContextRef,
): BuildContextRef[] {
  const key = contextRefKey(target);
  return refs.filter((item) => contextRefKey(item) !== key);
}

export function pruneRootContextRefs(
  refs: BuildContextRef[],
  rootId: string,
): BuildContextRef[] {
  if (!rootId) return refs;
  return refs.filter(
    (ref) =>
      !(
        (ref.type === "local_file" || ref.type === "local_dir") &&
        (ref.root_id || "") === rootId
      ),
  );
}

export interface LocalBreadcrumb {
  label: string;
  path: string;
}

/** 面包屑：根名 + 当前相对路径的逐级前缀。 */
export function localBreadcrumbs(rootName: string, path: string): LocalBreadcrumb[] {
  const crumbs: LocalBreadcrumb[] = [{ label: rootName, path: "" }];
  let current = "";
  for (const part of (path || "").split("/").filter(Boolean)) {
    current = current ? `${current}/${part}` : part;
    crumbs.push({ label: part, path: current });
  }
  return crumbs;
}

export function formatContextTokens(value: number): string {
  if (value < 1000) return String(value);
  if (value < 1_000_000) return `${(value / 1000).toFixed(value < 10000 ? 1 : 0)}k`;
  return `${(value / 1_000_000).toFixed(1)}M`;
}
