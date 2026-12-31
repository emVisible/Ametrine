import { API_BASE } from "./base";
import { loadEphemeralE2eeMemory } from "../utils/e2eeVault";
import { apiClient } from "./client";
import { readErrorMessage, type AttachmentPayload } from "./chat";
import type { BuildContextRef } from "./build";
import useAuthStore from "../stores/useAuthStore";
import { t } from "../i18n";

export type AmyIntent = "answer" | "research" | "task" | "memory";

export interface AmyMemoryChange {
  action: string;
  message?: string;
  changed?: Array<Record<string, unknown>>;
  superseded?: string[];
}

export interface MemoryInjectionPreferences {
  style: "warm" | "concise" | "narrative" | "custom";
  proactive_mentions: boolean;
  sensitive_default: "avoid" | "acknowledge" | "ask";
  custom: string;
}

export interface MemoryPreferences {
  auto_maintenance: boolean;
  auto_accept_hours: number;
  llm_extraction: boolean;
  daily_llm_limit: number;
  graph_recall: boolean;
  semantic_recall: boolean;
  remote_embedding_allowed: boolean;
  injection: MemoryInjectionPreferences;
}

export interface AmyDefaults {
  knowledge_default_enabled: boolean;
  knowledge_default_scope: {
    mode: "auto" | "explicit";
    sources: AmySourceRef[];
  };
}

export interface AmySourceRef {
  database_name: string;
  collection_name: string;
}

export interface AmyScope {
  mode: "auto" | "explicit" | "off" | string;
  has_kb: boolean;
  sources: AmySourceRef[];
  available: AmySourceRef[];
  excluded: { database_name: string; collection_name: string; reason: string; models?: string[] }[];
  reason: string | null;
}

export interface AmyCitation {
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
  locator?: {
    chunk_id?: number | null;
    section_path?: string | null;
    page?: number | null;
    ordinal?: number | null;
  } | null;
  version_label?: string | null;
  status?: string | null;
  valid_from?: string | null;
  valid_to?: string | null;
  domain?: string | null;
  language?: string | null;
  source_url?: string | null;
  section_path?: string | null;
  page?: number | null;
  ordinal?: number | null;
}

export interface AmyMemoryContext {
  type?: string;
  id?: string;
  date?: string;
  actor?: string;
  excerpt?: string;
}

export interface AmyTaskProposal {
  spec: Record<string, unknown>;
  project: {
    id: string;
    name: string;
    root_path?: string;
    capabilities?: Record<string, unknown>;
  };
}

export interface AmyProjectContext {
  projects: {
    id: string;
    name: string;
    revision: number;
    checkpoint_ids: number[];
    session_ids: string[];
  }[];
}

export interface AmyAgentToolEvent {
  type?: "tool_call" | "tool_result" | string;
  call_id?: string;
  name?: string;
  status?: string;
  summary?: string;
  args_chars?: number;
  chars?: number;
}

export interface AmyAgentInteractionOption {
  value?: string;
  label?: string;
}

export interface AmyAgentInteraction {
  interaction_id: string;
  kind: string;
  human_action: string;
  options?: Array<AmyAgentInteractionOption | string>;
  payload?: Record<string, unknown>;
  status?: "pending" | "answered" | "cancelled" | "timed_out" | string;
}

export interface AmyTurnMeta {
  turn_id?: string;
  route?: string;
  agent_mode?: "agent" | "chat_only" | "degraded" | string;
  agent_reason?: string;
  agent_session_id?: string;
  agent_run_id?: string;
  agent_workspace_id?: string;
  agent_workspace_name?: string;
  agent_permission?: string;
  agent_model_role?: string;
  agent_model_degraded?: boolean;
  agent_model_degraded_reason?: string | null;
  agent_policy_source?: string;
  agent_tool_summary?: AmyAgentToolEvent[];
  agent_interactions?: AmyAgentInteraction[];
  agent_usage?: Record<string, unknown>;
  intent?: AmyIntent;
  intent_source?: "auto" | "override" | string;
  memory_change?: AmyMemoryChange | null;
  memory_version?: string | null;
  memory_retrieved_ids?: string[];
  memory_injected_ids?: string[];
  memory_used_ids?: string[];
  kind?: string;
  status?: string;
  scope?: AmyScope | null;
  citations?: AmyCitation[];
  memory_context?: AmyMemoryContext[];
  memory_event_ids?: string[];
  evidence_status?: string;
  evidence_reason?: string | null;
  retrieval_trace_summary?: Record<string, unknown>;
  task_proposal?: AmyTaskProposal;
  task_id?: string;
  project_context?: AmyProjectContext;
  memory_proposal?: { text: string; why?: string };
  error?: { code?: string; message?: string };
}

export interface AmyEvent {
  type: string;
  [key: string]: unknown;
}

export type AmyMemoryMode = "auto" | "inject_only" | "off";

export interface AmyTurnRequest {
  message: string;
  conversation_id?: string;
  companion_id?: string;
  memory_mode?: AmyMemoryMode;
  project_id?: string;
  workspace_id?: string;
  attachments?: AttachmentPayload[];
  context_refs?: BuildContextRef[];
  scope?: {
    mode: "auto" | "explicit" | "off";
    sources: AmySourceRef[];
  };
}

export async function getAmyScope(): Promise<AmyScope> {
  return apiClient<AmyScope>("/chat/amy/scope");
}

export type AmyMetricEvent =
  | "citation_open"
  | "scope_changed"
  | "intent_overridden"
  | "task_confirmed"
  | "task_cancelled"
  | "memory_confirmed"
  | "stop_requested"
  | "thread_abandoned";

export function recordAmyMetric(
  event: AmyMetricEvent,
  payload: {
    conversation_id?: string;
    turn_id?: string;
    task_id?: string;
    intent?: string;
    index?: number;
    detail?: string;
  } = {},
): void {
  void apiClient<{ ok: boolean }>("/chat/amy/metrics", {
    method: "POST",
    body: { event, ...payload },
  }).catch(() => undefined);
}

function authHeaders(): Record<string, string> {
  const token = useAuthStore.getState().token;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function streamAmyTurn(
  dto: AmyTurnRequest,
  onEvent: (event: AmyEvent) => void,
  onError: (error: Error) => void,
  signal?: AbortSignal,
): Promise<void> {
  const ephemeralE2ee = await loadEphemeralE2eeMemory(
    useAuthStore.getState().token,
  ).catch(() => []);
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({
        surface: "amy",
        message: dto.message,
        conversation_id: dto.conversation_id,
        companion_id: dto.companion_id,
        memory_mode: dto.memory_mode,
        ...(dto.project_id ? { project_id: dto.project_id } : {}),
        ...(dto.workspace_id ? { workspace_id: dto.workspace_id } : {}),
        scope: dto.scope,
        attachments: dto.attachments ?? [],
        ...(dto.context_refs?.length ? { context_refs: dto.context_refs } : {}),
        ...(ephemeralE2ee.length ? { e2ee_memory: ephemeralE2ee } : {}),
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
      const event = JSON.parse(payload) as AmyEvent;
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

export interface AmySoulVersionInfo {
  version: string;
  revision: number;
  sha256: string;
  note: string;
  is_active: boolean;
  created_by: number | null;
  created_at: string | null;
}

export interface AmySoulView {
  version: string;
  revision: number;
  sha256: string;
  content: string;
  versions: AmySoulVersionInfo[];
}

export interface AmySoulPreview {
  base_version: string;
  changed: boolean;
  diff: string;
  sha256: string;
}

export interface AmyInteractionRespondBody {
  outcome?: "allowed-once" | "rejected" | "cancelled";
  option?: string;
  answer?: string;
  answers?: Array<Record<string, unknown>>;
  response?: Record<string, unknown>;
}

export function respondAmyInteraction(
  interactionId: string,
  body: AmyInteractionRespondBody,
): Promise<{
  ok: boolean;
  interaction_id: string;
  status: string;
  response: Record<string, unknown>;
}> {
  return apiClient(
    `/chat/amy/interactions/${encodeURIComponent(interactionId)}/respond`,
    { method: "POST", body },
  );
}

export const amyAPI = {
  soul: () => apiClient<AmySoulView>("/chat/amy/soul"),
  previewSoul: (content: string) =>
    apiClient<AmySoulPreview>("/chat/amy/soul/preview", {
      method: "POST",
      body: { content },
    }),
  createSoulVersion: (body: {
    content: string;
    note: string;
    base_version: string;
  }) =>
    apiClient<AmySoulVersionInfo>("/chat/amy/soul", {
      method: "POST",
      body,
    }),
  rollbackSoul: (body: { version: string; base_version: string; note: string }) =>
    apiClient<AmySoulVersionInfo>("/chat/amy/soul/rollback", {
      method: "POST",
      body,
    }),
};
