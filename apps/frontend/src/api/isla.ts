import { API_BASE } from "./base";
import { apiClient } from "./client";
import { readErrorMessage } from "./chat";
import useAuthStore from "../stores/useAuthStore";
import { t } from "../i18n";

export type IslaIntent = "answer" | "research" | "task" | "memory";

export interface IslaSourceRef {
  database_name: string;
  collection_name: string;
}

export interface IslaScope {
  mode: "auto" | "explicit" | "off" | string;
  has_kb: boolean;
  sources: IslaSourceRef[];
  available: IslaSourceRef[];
  excluded: { database_name: string; collection_name: string; reason: string; models?: string[] }[];
  reason: string | null;
}

export interface IslaCitation {
  index: number;
  source_type: string;
  title: string;
  document_id?: string;
  chunk_id?: number | null;
  database_name?: string;
  collection_name?: string;
  snippet?: string;
  relevance_score?: number | null;
  available?: boolean;
  usage?: "cited" | "retrieved" | "unavailable" | "context_provided" | string;
  locator?: { chunk_id?: number | null } | null;
}

export interface IslaMemoryContext {
  type?: string;
  id?: string;
  date?: string;
  actor?: string;
  excerpt?: string;
}

export interface IslaTaskProposal {
  spec: Record<string, unknown>;
  project: {
    id: string;
    name: string;
    root_path?: string;
    capabilities?: Record<string, unknown>;
  };
}

export interface IslaTurnMeta {
  turn_id?: string;
  intent?: IslaIntent;
  intent_source?: "auto" | "override" | string;
  kind?: string;
  status?: string;
  scope?: IslaScope | null;
  citations?: IslaCitation[];
  memory_context?: IslaMemoryContext[];
  memory_event_ids?: string[];
  evidence_status?: string;
  evidence_reason?: string | null;
  retrieval_trace_summary?: Record<string, unknown>;
  task_proposal?: IslaTaskProposal;
  task_id?: string;
  memory_proposal?: { text: string; why?: string };
  error?: { code?: string; message?: string };
}

export interface IslaEvent {
  type: string;
  [key: string]: unknown;
}

export interface IslaTurnRequest {
  message: string;
  conversation_id?: string;
  intent?: IslaIntent;
  scope?: {
    mode: "auto" | "explicit" | "off";
    sources: IslaSourceRef[];
  };
}

export async function getIslaScope(): Promise<IslaScope> {
  return apiClient<IslaScope>("/chat/isla/scope");
}

export type IslaMetricEvent =
  | "citation_open"
  | "scope_changed"
  | "intent_overridden"
  | "task_confirmed"
  | "task_cancelled"
  | "memory_confirmed"
  | "stop_requested"
  | "thread_abandoned";

export function recordIslaMetric(
  event: IslaMetricEvent,
  payload: {
    conversation_id?: string;
    turn_id?: string;
    task_id?: string;
    intent?: string;
    index?: number;
    detail?: string;
  } = {},
): void {
  void apiClient<{ ok: boolean }>("/chat/isla/metrics", {
    method: "POST",
    body: { event, ...payload },
  }).catch(() => undefined);
}

function authHeaders(): Record<string, string> {
  const token = useAuthStore.getState().token;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function streamIslaTurn(
  dto: IslaTurnRequest,
  onEvent: (event: IslaEvent) => void,
  onError: (error: Error) => void,
  signal?: AbortSignal,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({
        surface: "isla",
        message: dto.message,
        conversation_id: dto.conversation_id,
        intent: dto.intent,
        scope: dto.scope,
        attachments: [],
        options: { stream: true },
      }),
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") return;
    onError(error instanceof Error ? error : new Error(t("errors.requestFailed")));
    return;
  }
  if (response.status === 401) {
    useAuthStore.getState().logout();
    onError(new Error(t("errors.unauthorized")));
    return;
  }
  if (!response.ok) {
    const detail = await readErrorMessage(response);
    onError(new Error(detail || t("errors.fallback", { status: response.status })));
    return;
  }
  const reader = response.body?.getReader();
  if (!reader) {
    onError(new Error(t("errors.noStream")));
    return;
  }
  const decoder = new TextDecoder();
  let buffer = "";
  let completed = false;
  const consume = (line: string) => {
    const trimmed = line.trim();
    if (!trimmed.startsWith("data:")) return;
    const payload = trimmed.slice(5).trim();
    if (!payload || payload === "[DONE]") return;
    try {
      const event = JSON.parse(payload) as IslaEvent;
      if (event && typeof event.type === "string") {
        if (event.type === "done") completed = true;
        onEvent(event);
      }
    } catch {
      // 非 JSON 帧不参与渲染
    }
  };
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      for (const line of lines) consume(line);
    }
    consume(buffer);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") return;
    onError(error instanceof Error ? error : new Error(t("errors.readFailed")));
    return;
  }
  if (!completed) onError(new Error(t("errors.emptyStream")));
}
