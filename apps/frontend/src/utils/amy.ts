import type { PaTask } from "../api/pa";

export type AmyTab =
  | "workflow"
  | "projects"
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
  "projects",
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


/** PA 任务执行抽屉 URL 参数：?task=<id>，空值视为关闭。 */
export function taskDrawerParam(searchParams: URLSearchParams): string | null {
  const value = searchParams.get("task")?.trim() || "";
  return value || null;
}

export function withTaskDrawerParam(
  searchParams: URLSearchParams,
  taskId: string | null,
): URLSearchParams {
  const next = new URLSearchParams(searchParams);
  const trimmed = taskId?.trim() || "";
  if (trimmed) next.set("task", trimmed);
  else next.delete("task");
  return next;
}

export type TaskDrawerPhase = "loading" | "error" | "ready" | "empty";

/** PA 任务抽屉内容阶段：加载中 / 任务不存在或读取失败 / 任务就绪 / 空响应。 */
export function taskDrawerPhase(input: {
  isLoading: boolean;
  isError: boolean;
  hasTask: boolean;
}): TaskDrawerPhase {
  if (input.isLoading) return "loading";
  if (input.isError) return "error";
  return input.hasTask ? "ready" : "empty";
}
