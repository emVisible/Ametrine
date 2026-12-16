export interface ApprovalArgumentEntry {
  label: string;
  value: string;
}

const FIELD_ORDER = [
  "command",
  "workdir",
  "cwd",
  "file_path",
  "path",
  "url",
  "query",
  "pattern",
  "content",
  "old_string",
  "new_string",
  "description",
];

function formatArg(key: string, value: unknown): string {
  if (typeof value === "string") {
    if (key === "content" || key === "old_string" || key === "new_string") {
      if (value.length > 400) {
        return `${value.slice(0, 400)} … (${value.length} chars)`;
      }
    }
    return value;
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function approvalDetailsPayload(
  payload: Record<string, unknown> | null | undefined,
): Record<string, unknown> | null {
  const details = payload?.details;
  if (!details || typeof details !== "object" || Array.isArray(details)) return null;
  return details as Record<string, unknown>;
}

export function hasApprovalDetails(
  payload: Record<string, unknown> | null | undefined,
): boolean {
  const details = approvalDetailsPayload(payload);
  if (!details) return false;
  return details.arguments !== undefined && details.arguments !== null;
}

export function approvalArgumentEntries(argumentsValue: unknown): ApprovalArgumentEntry[] {
  if (
    argumentsValue &&
    typeof argumentsValue === "object" &&
    !Array.isArray(argumentsValue)
  ) {
    const obj = argumentsValue as Record<string, unknown>;
    const entries: ApprovalArgumentEntry[] = [];
    for (const key of FIELD_ORDER) {
      if (Object.prototype.hasOwnProperty.call(obj, key)) {
        entries.push({ label: key, value: formatArg(key, obj[key]) });
      }
    }
    const rest = Object.keys(obj).filter((key) => !FIELD_ORDER.includes(key));
    if (rest.length) {
      entries.push({
        label: "arguments",
        value: JSON.stringify(
          Object.fromEntries(rest.map((key) => [key, obj[key]])),
          null,
          2,
        ),
      });
    }
    if (entries.length) return entries;
  }
  return [
    {
      label: "arguments",
      value:
        typeof argumentsValue === "string"
          ? argumentsValue
          : JSON.stringify(argumentsValue ?? null, null, 2),
    },
  ];
}
