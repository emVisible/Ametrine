export type Tab =
  | "general"
  | "agent"
  | "quota"
  | "devices"
  | "offline"
  | "share"
  | "kernel"
  | "access";

const BASE_TABS: Tab[] = ["general", "agent", "quota", "devices", "offline", "share"];

export function resolveSettingsTab(
  raw: string | null,
  opts: { isAdmin: boolean; hasTenantGovernance: boolean },
): Tab {
  const allowed = new Set<string>(BASE_TABS);
  if (opts.isAdmin) allowed.add("kernel");
  if (opts.isAdmin || opts.hasTenantGovernance) allowed.add("access");
  return raw && allowed.has(raw) ? (raw as Tab) : "general";
}
