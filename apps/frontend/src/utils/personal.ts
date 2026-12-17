export type PersonalTab = "today" | "memory" | "timeline" | "lineage" | "system";

export const PERSONAL_TABS: readonly PersonalTab[] = [
  "today",
  "memory",
  "timeline",
  "lineage",
  "system",
] as const;

export function parsePersonalTab(value: string | null | undefined): PersonalTab {
  return PERSONAL_TABS.includes(value as PersonalTab)
    ? (value as PersonalTab)
    : "today";
}
