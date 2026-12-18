import type { User } from "../types/user";

export type ResponsePreferences = {
  language: "" | "zh" | "en";
  length: "" | "concise" | "balanced" | "detailed";
  format: "" | "prose" | "bullets" | "mixed";
  clarify: "" | "ask" | "direct";
  extra: string;
};

export const EXTRA_MAX_CHARS = 500;

export const EMPTY_RESPONSE_PREFERENCES: ResponsePreferences = {
  language: "",
  length: "",
  format: "",
  clarify: "",
  extra: "",
};

function allowed<T extends string>(value: unknown, values: readonly T[]): T | "" {
  return typeof value === "string" && (values as readonly string[]).includes(value)
    ? (value as T)
    : "";
}

/** 读取服务端偏好；旧的 system_prompt 只作为短补充迁移进 extra，绝不再拼 system。 */
export function readResponsePreferences(
  user: Pick<User, "preferences" | "system_prompt">,
): ResponsePreferences {
  const raw = user.preferences?.response;
  if (raw && typeof raw === "object") {
    const rec = raw as Record<string, unknown>;
    const out: ResponsePreferences = {
      language: allowed(rec.language, ["zh", "en"]),
      length: allowed(rec.length, ["concise", "balanced", "detailed"]),
      format: allowed(rec.format, ["prose", "bullets", "mixed"]),
      clarify: allowed(rec.clarify, ["ask", "direct"]),
      extra: typeof rec.extra === "string" ? rec.extra.slice(0, EXTRA_MAX_CHARS) : "",
    };
    if (out.language || out.length || out.format || out.clarify || out.extra.trim()) {
      return out;
    }
  }
  const legacy = (user.system_prompt ?? "").trim();
  if (legacy) {
    return { ...EMPTY_RESPONSE_PREFERENCES, extra: legacy.slice(0, EXTRA_MAX_CHARS) };
  }
  return { ...EMPTY_RESPONSE_PREFERENCES };
}

/** 写回服务端时去掉空字段，只保留用户明确设过的偏好。 */
export function compactResponsePreferences(
  prefs: ResponsePreferences,
): Record<string, string> {
  const out: Record<string, string> = {};
  if (prefs.language) out.language = prefs.language;
  if (prefs.length) out.length = prefs.length;
  if (prefs.format) out.format = prefs.format;
  if (prefs.clarify) out.clarify = prefs.clarify;
  const extra = prefs.extra.trim();
  if (extra) out.extra = extra.slice(0, EXTRA_MAX_CHARS);
  return out;
}
