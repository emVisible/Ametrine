export const COMPANION_COLORS = [
  "rose",
  "amber",
  "emerald",
  "sky",
  "violet",
  "slate",
] as const;

export const COMPANION_COLOR_HEX: Record<string, string> = {
  rose: "#e11d48",
  amber: "#d97706",
  emerald: "#059669",
  sky: "#0284c7",
  violet: "#7c3aed",
  slate: "#64748b",
};

export function companionColorHex(color?: string | null): string {
  return COMPANION_COLOR_HEX[color || "rose"] ?? "#e11d48";
}

export function isAmyCompanion(companion?: {
  id?: string;
  is_default?: boolean;
} | null): boolean {
  return !companion || companion.id === "amy" || companion.is_default === true;
}
