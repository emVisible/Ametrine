import type { BuildCapabilities } from "../api/build";
import type { PaNetworkMode, PaTask, PaTaskNetwork } from "../api/pa";
import type { MsgKey } from "../i18n";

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

export type TaskNetworkChoice = "inherit" | PaNetworkMode;

export function toTaskNetworkChoice(value: unknown): TaskNetworkChoice {
  return value === "off" || value === "allowlist" || value === "full"
    ? value
    : "inherit";
}

export function taskNetworkDraft(network: PaTaskNetwork | null | undefined): {
  choice: TaskNetworkChoice;
  hostsText: string;
} {
  if (!network) return { choice: "inherit", hostsText: "" };
  return {
    choice: toTaskNetworkChoice(network.mode),
    hostsText: (network.hosts ?? []).join("\n"),
  };
}

export function taskNetworkPayload(
  choice: TaskNetworkChoice,
  hostsText: string,
): PaTaskNetwork | null {
  if (choice === "inherit") return null;
  if (choice !== "allowlist") return { mode: choice, hosts: [] };
  const hosts: string[] = [];
  for (const line of hostsText.split(/[\n,]+/)) {
    const host = line.trim().toLowerCase();
    if (host && !hosts.includes(host)) hosts.push(host);
  }
  return { mode: "allowlist", hosts };
}

export function taskNetworkValid(
  choice: TaskNetworkChoice,
  hostsText: string,
): boolean {
  if (choice !== "allowlist") return true;
  return (taskNetworkPayload(choice, hostsText)?.hosts.length ?? 0) > 0;
}

type NetworkTranslate = (
  key: MsgKey,
  vars?: Record<string, string | number>,
) => string;

export function networkSummary(
  network: Pick<PaTaskNetwork, "mode" | "hosts"> | BuildCapabilities["network"] | null | undefined,
  t: NetworkTranslate,
): string {
  if (!network || network.mode === "off") return t("amy.netOff");
  if (network.mode === "full") return t("amy.netFull");
  const hosts = network.hosts ?? [];
  if (!hosts.length) return t("amy.netOff");
  return t("amy.netAllowlistValue", { hosts: hosts.join(", ") });
}
