import type { BuildCapabilities } from "../api/build";
import type { PaNetworkMode, PaTask, PaTaskNetwork } from "../api/pa";
import type { MsgKey } from "../i18n";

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
  if (!network || network.mode === "off") return t("isla.netOff");
  if (network.mode === "full") return t("isla.netFull");
  const hosts = network.hosts ?? [];
  if (!hosts.length) return t("isla.netOff");
  return t("isla.netAllowlistValue", { hosts: hosts.join(", ") });
}
