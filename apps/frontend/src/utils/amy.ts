import type { PaTask } from "../api/pa";

export type AmyTab =
  | "workflow"
  | "memory"
  | "timeline"
  | "lineage"
  | "system";
export type AmyRecordTab = "memory" | "timeline" | "lineage" | "system";

export const AMY_PRIMARY_TABS: readonly AmyTab[] = [
  "workflow",
  "memory",
  "timeline",
  "lineage",
] as const;

export const AMY_TABS: readonly AmyTab[] = [
  ...AMY_PRIMARY_TABS,
  "system",
] as const;

export function parseAmyTab(value: string | null | undefined): AmyTab {
  if (value === "today") return "memory";
  return AMY_TABS.includes(value as AmyTab) ? (value as AmyTab) : "workflow";
}

/** 迁移前的 `/amy?tab=workbench` 深链，统一转到概览工作台。 */
export function isLegacyAmyWorkbenchTab(value: string | null | undefined): boolean {
  return value === "workbench";
}

const ENDED_STAGES = new Set(["done", "cancelled"]);

export function splitAmyTasks<T extends Pick<PaTask, "stage">>(
  tasks: T[],
): { active: T[]; ended: T[] } {
  return {
    active: tasks.filter((task) => !ENDED_STAGES.has(task.stage)),
    ended: tasks.filter((task) => ENDED_STAGES.has(task.stage)),
  };
}

