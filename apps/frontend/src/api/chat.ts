// src/api/chat.ts
import { t } from "../i18n";

export interface StreamMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AttachmentPayload {
  name: string;
  kind?: "text" | "image";
  text?: string;
  data?: string;
  mime_type?: string;
  size?: number | null;
  truncated?: boolean;
}

/**
 * 后端把「模型未加载」「Milvus 不可用」都表现为裸 500，直接展示 HTTP 码对用户没有意义。
 * 这里把状态码翻译成当前语言里可行动的提示。
 */
export function describeStatus(status: number): string {
  switch (status) {
    case 400:
      return t("errors.badRequest");
    case 401:
      return t("errors.unauthorized");
    case 403:
      return t("errors.forbidden");
    case 404:
      return t("errors.notFound");
    case 500:
      return t("errors.serverError");
    case 502:
    case 503:
    case 504:
      return t("errors.unavailable");
    default:
      return t("errors.fallback", { status });
  }
}

const ERROR_KEYS = ["message", "detail", "error"] as const;

/**
 * 从后端错误信封里取可行动的文案。
 *
 * 后端对聊天失败的说明（远端角色未绑定、Provider 限流/额度不足/密钥被拒、
 * 并发上限、embedding 模型混库守卫……）本来就写在 `message` 里；旧实现只对
 * 403/409 透出，其余状态一律换成「后端或模型服务暂时不可用」，把最该看的原因丢了。
 */
export function errorMessageFromPayload(payload: unknown): string | null {
  if (!payload || typeof payload !== "object") return null;
  const obj = payload as Record<string, unknown>;
  for (const key of ERROR_KEYS) {
    const value = obj[key];
    if (typeof value === "string" && value.trim()) return value.trim();
    if (value && typeof value === "object") {
      const nested = (value as Record<string, unknown>).message;
      if (typeof nested === "string" && nested.trim()) return nested.trim();
    }
  }
  return null;
}

/** 读一次失败响应体；不是 JSON（如代理回的错误页）或没有可用文案时返回 null。 */
export async function readErrorMessage(response: Response): Promise<string | null> {
  try {
    const text = await response.text();
    if (!text) return null;
    try {
      return errorMessageFromPayload(JSON.parse(text));
    } catch {
      const trimmed = text.trim();
      if (!trimmed || trimmed.startsWith("<")) return null;
      return trimmed.slice(0, 300);
    }
  } catch {
    return null;
  }
}

/** 后端在流里报的错（上游模型中断、块间空闲超时）是 `{"error": "…"}` 这样一行。 */
type StreamEvent = { kind: "token"; text: string } | { kind: "error"; message: string };

/** 后端可能以 SSE 帧（`data: {...}`）或 NDJSON 行返回，两种都要能解。 */
export function parseDataLine(line: string): StreamEvent | null {
  const trimmed = line.trim();
  if (!trimmed || trimmed.startsWith(":")) return null;
  const payload = trimmed.startsWith("data:")
    ? trimmed.slice(5).trim()
    : trimmed;
  if (!payload || payload === "[DONE]") return null;
  try {
    const parsed = JSON.parse(payload);
    if (typeof parsed === "string") return parsed ? { kind: "token", text: parsed } : null;
    if (parsed && typeof parsed === "object") {
      // 这一支必须排在 content 之前：错误行没有 content，过去它被当成「没内容的行」
      // 静默丢掉，于是模型中途死掉时界面留下的是一条看起来正常的空白气泡。
      if (typeof parsed.error === "string" && parsed.error) {
        return { kind: "error", message: parsed.error };
      }
      if (parsed.type === "error" && typeof parsed.message === "string" && parsed.message) {
        return { kind: "error", message: parsed.message };
      }
      if (typeof parsed.content === "string") return { kind: "token", text: parsed.content };
      if (typeof parsed.token === "string") return { kind: "token", text: parsed.token };
      if (typeof parsed.delta === "string") return { kind: "token", text: parsed.delta };
    }
    return null;
  } catch {
    // 不是 JSON 的行按纯文本 token 处理，避免流被静默丢弃
    return payload ? { kind: "token", text: payload } : null;
  }
}

/**
 * 读一路推理流。三种结局，各归其一：
 * · 有内容且流正常结束 → onComplete
 * · 流里出现 error 行 → onError（把服务端那句可行动的解释原样带上）
 * · 流结束却一个 token 都没有 → onError。这不是理论分支：上游 worker 进入
 *   sticky CUDA 错误之后，后端就是这么「200 + 空体」结束的。
 */
export async function readStream(
  response: Response,
  onToken: (token: string) => void,
  onComplete: () => void,
  onError: (error: Error) => void,
) {
  const reader = response.body?.getReader();
  if (!reader) {
    onError(new Error(t("errors.noStream")));
    return;
  }

  const decoder = new TextDecoder();
  let buffer = "";
  let sawToken = false;
  let streamError: string | null = null;

  const consume = (line: string): void => {
    const event = parseDataLine(line);
    if (!event) return;
    if (event.kind === "error") {
      streamError = event.message;
      return;
    }
    if (event.text) {
      sawToken = true;
      onToken(event.text);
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
    if (error instanceof DOMException && error.name === "AbortError") {
      onComplete();
      return;
    }
    onError(error instanceof Error ? error : new Error(t("errors.readFailed")));
    return;
  }

  if (streamError) {
    onError(new Error(streamError));
    return;
  }
  if (!sawToken) {
    onError(new Error(t("errors.emptyStream")));
    return;
  }
  onComplete();
}
