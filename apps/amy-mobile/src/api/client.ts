import type {
  MobileArtifact,
  MobileArtifactContent,
  MobileAttentionRespondBody,
  MobileControlBody,
  MobileDispatchBody,
  MobileDispatchOptions,
  MobileCompanion,
  MobileInbox,
  MobileMemoryCard,
  MobileMemoryConflict,
  MobileMemoryDigest,
  MobileMemoryList,
  MobileMemoryRecall,
  MobileMemoryRememberBody,
  MobileMemorySyncResult,
  MobileMe,
  MobilePushConfig,
  MobileTaskDetail,
  MobileTaskList,
  MobilePairResult,
  NativePushTokenBody,
  NativePushTokenInfo,
  MobileProjectCheckpointPage,
  MobileProjectDetail,
  MobileProjectList,
  MobileProjectMessageBody,
} from "./contracts";

export class AmyApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "AmyApiError";
    this.status = status;
  }
}

export class AmyUnauthorizedError extends AmyApiError {
  constructor(message = "设备未授权或已撤销") {
    super(message, 401);
    this.name = "AmyUnauthorizedError";
  }
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  token?: string | null;
  timeoutMs?: number;
}

async function requestError(response: Response): Promise<AmyApiError> {
  let raw = "";
  try {
    raw = await response.text();
  } catch {
    raw = "";
  }
  let message = raw;
  if (raw) {
    try {
      const parsed = JSON.parse(raw) as { message?: unknown; detail?: unknown };
      const text = [parsed.message, parsed.detail].find(
        (value) => typeof value === "string",
      );
      if (text) message = text as string;
    } catch {
      /* keep raw */
    }
  }
  if (response.status === 401) {
    return new AmyUnauthorizedError(message || "设备未授权或已撤销");
  }
  return new AmyApiError(message || `HTTP ${response.status}`, response.status);
}

export async function apiRequest<T>(
  baseUrl: string,
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const { method = "GET", body, token, timeoutMs = 15000 } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  try {
    let response: Response;
    try {
      response = await fetch(`${baseUrl}${path}`, {
        method,
        headers,
        body: body !== undefined && method !== "GET" ? JSON.stringify(body) : undefined,
        signal: controller.signal,
      });
    } catch (error) {
      if (error instanceof Error && error.name === "AbortError") {
        throw new AmyApiError("请求超时", 0);
      }
      throw new AmyApiError(
        error instanceof Error && error.message ? error.message : "网络错误",
        0,
      );
    }
    if (!response.ok) throw await requestError(response);
    const envelope = (await response.json()) as { data: T };
    return envelope.data;
  } finally {
    clearTimeout(timer);
  }
}

export function pairDevice(
  baseUrl: string,
  code: string,
  deviceName: string,
): Promise<MobilePairResult> {
  return apiRequest<MobilePairResult>(baseUrl, "/api/mobile/pair", {
    method: "POST",
    body: { code, device_name: deviceName },
  });
}

export function createAmyApi(baseUrl: string, token: string) {
  const authed = <T>(
    path: string,
    options: Omit<RequestOptions, "token"> = {},
  ) => apiRequest<T>(baseUrl, path, { ...options, token });
  return {
    me: () => authed<MobileMe>("/api/mobile/me"),
    config: () => authed<MobilePushConfig>("/api/mobile/config"),
    inbox: () => authed<MobileInbox>("/api/mobile/inbox"),
    tasks: (limit = 20, offset = 0) =>
      authed<MobileTaskList>(`/api/mobile/tasks?limit=${limit}&offset=${offset}`),
    dispatchOptions: () =>
      authed<MobileDispatchOptions>("/api/mobile/dispatch-options"),
    projects: () => authed<MobileProjectList>("/api/mobile/projects"),
    project: (id: string) =>
      authed<MobileProjectDetail>(`/api/mobile/projects/${encodeURIComponent(id)}`),
    projectCheckpoints: (id: string, sessionId: string, limit = 20, offset = 0) =>
      authed<MobileProjectCheckpointPage>(
        `/api/mobile/projects/${encodeURIComponent(id)}/sessions/${encodeURIComponent(sessionId)}/checkpoints?limit=${limit}&offset=${offset}`,
      ),
    sendProjectMessage: (id: string, body: MobileProjectMessageBody) =>
      authed<{ session_id: string; run_id?: string | null; queued: boolean }>(
        `/api/mobile/projects/${encodeURIComponent(id)}/messages`,
        { method: "POST", body },
      ),
    memoryRecall: (query: string, limit = 5) =>
      authed<MobileMemoryRecall>(
        `/api/mobile/memory/recall?q=${encodeURIComponent(query)}&limit=${limit}`,
      ),
    memorySync: (cursor?: string | null, limit = 200) => {
      const params = new URLSearchParams();
      if (cursor) params.set("cursor", cursor);
      params.set("limit", String(limit));
      return authed<MobileMemorySyncResult>(
        `/api/mobile/memory/sync?${params.toString()}`,
      );
    },
    memoryCompanions: () =>
      authed<{ items: MobileCompanion[]; colors: string[]; default_id: string }>(
        "/api/mobile/memory/companions",
      ),
    memoryDigest: (companion = "amy") =>
      authed<MobileMemoryDigest>(
        `/api/mobile/memory/digest?companion=${encodeURIComponent(companion)}`,
      ),
    memoryTimeline: (companion = "amy", limit = 100) =>
      authed<MobileMemoryList>(
        `/api/mobile/memory/timeline?companion=${encodeURIComponent(companion)}&limit=${limit}`,
      ),
    memoryItems: (
      params: {
        status?: string;
        space?: string;
        memory_type?: string;
        q?: string;
        limit?: number;
        offset?: number;
      } = {},
    ) => {
      const query = new URLSearchParams();
      for (const [key, value] of Object.entries(params)) {
        if (value !== undefined && value !== "") query.set(key, String(value));
      }
      const suffix = query.toString();
      return authed<MobileMemoryList>(
        `/api/mobile/memory/items${suffix ? `?${suffix}` : ""}`,
      );
    },
    rememberMemory: (body: MobileMemoryRememberBody) =>
      authed<{ item: MobileMemoryCard; message: string }>(
        "/api/mobile/memory/items",
        { method: "POST", body },
      ),
    acceptMemoryCandidate: (id: string) =>
      authed<{ item: MobileMemoryCard; message: string }>(
        `/api/mobile/memory/candidates/${encodeURIComponent(id)}/accept`,
        { method: "POST", body: {} },
      ),
    rejectMemoryCandidate: (id: string) =>
      authed<{ item: MobileMemoryCard; message: string }>(
        `/api/mobile/memory/candidates/${encodeURIComponent(id)}/reject`,
        { method: "POST" },
      ),
    memoryConflicts: () =>
      authed<{ conflicts: MobileMemoryConflict[] }>("/api/mobile/memory/conflicts"),
    resolveMemoryConflict: (id: string, action: string, note = "") =>
      authed<{ ok: boolean; active_ids: string[]; action: string }>(
        `/api/mobile/memory/conflicts/${encodeURIComponent(id)}/resolve`,
        { method: "POST", body: { action, note } },
      ),
    memoryFeedback: (id: string, signal: "helpful" | "stale" | "wrong" | "corrected", note = "") =>
      authed<{ item: MobileMemoryCard; ok: boolean }>(
        `/api/mobile/memory/items/${encodeURIComponent(id)}/feedback`,
        { method: "POST", body: { signal, note } },
      ),
    withholdMemory: (id: string) =>
      authed<{ item: MobileMemoryCard; message: string }>(
        `/api/mobile/memory/items/${encodeURIComponent(id)}/withhold`,
        { method: "POST" },
      ),
    restoreWithheldMemory: (id: string) =>
      authed<{ item: MobileMemoryCard; message: string }>(
        `/api/mobile/memory/items/${encodeURIComponent(id)}/restore-withheld`,
        { method: "POST" },
      ),
    forgetMemory: (id: string, reason = "用户忘记") =>
      authed<{ item: MobileMemoryCard; message: string }>(
        `/api/mobile/memory/items/${encodeURIComponent(id)}?reason=${encodeURIComponent(reason)}`,
        { method: "DELETE" },
      ),
    eraseMemory: (id: string, reason = "") =>
      authed<{ ok: boolean; item_id: string; erased_traces: number }>(
        `/api/mobile/memory/items/${encodeURIComponent(id)}/erase`,
        { method: "POST", body: { confirm: true, reason } },
      ),
    dispatchTask: (body: MobileDispatchBody) =>
      authed<MobileTaskDetail>("/api/mobile/tasks", {
        method: "POST",
        body,
      }),
    task: (taskId: string) =>
      authed<MobileTaskDetail>(`/api/mobile/tasks/${encodeURIComponent(taskId)}`),
    taskArtifacts: (taskId: string) =>
      authed<{ items: MobileArtifact[]; count: number }>(
        `/api/mobile/tasks/${encodeURIComponent(taskId)}/artifacts`,
      ),
    artifactContent: (taskId: string, artifactId: string) =>
      authed<MobileArtifactContent>(
        `/api/mobile/tasks/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(artifactId)}/content`,
      ),
    controlTask: (taskId: string, body: MobileControlBody) =>
      authed<MobileTaskDetail>(
        `/api/mobile/tasks/${encodeURIComponent(taskId)}/control`,
        { method: "POST", body },
      ),
    respondAttention: (attentionId: string, body: MobileAttentionRespondBody) =>
      authed<MobileAttentionLike>(
        `/api/mobile/attention/${encodeURIComponent(attentionId)}/respond`,
        { method: "POST", body },
      ),
    subscribeNativePush: (body: NativePushTokenBody) =>
      authed<NativePushTokenInfo>("/api/mobile/push/native-tokens", {
        method: "POST",
        body,
      }),
    unsubscribeNativePush: (token: string) =>
      authed<{ ok: boolean; id: string }>("/api/mobile/push/native-tokens", {
        method: "DELETE",
        body: { token },
      }),
    logout: () =>
      authed<{ ok: boolean; id: string }>("/api/mobile/logout", {
        method: "POST",
      }),
  };
}

type MobileAttentionLike = {
  id: string;
  task_id: string;
  kind: string;
  human_action: string;
  options: unknown[];
  status: string;
};

export type AmyApi = ReturnType<typeof createAmyApi>;

export function friendlyPairError(error: unknown): string {
  if (error instanceof AmyApiError) {
    if (error.status === 400) return "配对码无效或已过期";
    if (error.status === 429) return "尝试次数过多，请稍后再试";
    if (error.status === 0) return "无法连接服务器，请检查地址与网络";
    return error.message;
  }
  return error instanceof Error ? error.message : "未知错误";
}
