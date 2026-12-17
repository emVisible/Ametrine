import type { PaTask } from "../api/pa";

export type IslaTab =
  | "workflow"
  | "memory"
  | "timeline"
  | "lineage"
  | "workbench"
  | "system";
export type IslaRecordTab = "memory" | "timeline" | "lineage" | "system";

export const ISLA_PRIMARY_TABS: readonly IslaTab[] = [
  "workflow",
  "memory",
  "timeline",
  "lineage",
  "workbench",
] as const;

export const ISLA_TABS: readonly IslaTab[] = [
  ...ISLA_PRIMARY_TABS,
  "system",
] as const;

export function parseIslaTab(value: string | null | undefined): IslaTab {
  if (value === "today") return "memory";
  return ISLA_TABS.includes(value as IslaTab) ? (value as IslaTab) : "workflow";
}

export type IslaBriefFocus = "pending" | "active" | "candidates" | "quiet";

const ACTIVE_STAGES = new Set(["queued", "working"]);
const ENDED_STAGES = new Set(["done", "cancelled"]);

export interface IslaBriefCounts {
  pending: number;
  active: number;
  candidates: number;
}

export function splitIslaTasks<T extends Pick<PaTask, "stage">>(
  tasks: T[],
): { active: T[]; ended: T[] } {
  return {
    active: tasks.filter((task) => !ENDED_STAGES.has(task.stage)),
    ended: tasks.filter((task) => ENDED_STAGES.has(task.stage)),
  };
}

export function buildIslaBrief(
  tasks: Pick<PaTask, "stage">[],
  pendingAttention: number,
  candidates: number,
): IslaBriefCounts {
  return {
    pending: Math.max(0, pendingAttention),
    active: tasks.filter((task) => ACTIVE_STAGES.has(task.stage)).length,
    candidates: Math.max(0, candidates),
  };
}

/** What the quiet one-line brief should lead with, in attention-priority order. */
export function islaBriefFocus(counts: IslaBriefCounts): IslaBriefFocus {
  if (counts.pending > 0) return "pending";
  if (counts.active > 0) return "active";
  if (counts.candidates > 0) return "candidates";
  return "quiet";
}
