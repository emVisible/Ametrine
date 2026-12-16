import type { MsgKey } from "../i18n";

export const PA_STAGE_KEY: Record<string, MsgKey> = {
  queued: "isla.stageQueued",
  working: "isla.stageWorking",
  needs_you: "isla.stageNeedsYou",
  blocked: "isla.stageBlocked",
  failed: "isla.stageFailed",
  interrupted: "isla.stageInterrupted",
  review_ready: "isla.stageReviewReady",
  done: "isla.stageDone",
  cancelled: "isla.stageCancelled",
};

export function paStageKey(stage: string): MsgKey {
  return PA_STAGE_KEY[stage] ?? "isla.stageQueued";
}

export function paStageTone(
  stage: string,
): "neutral" | "accent" | "warning" | "danger" | "success" {
  if (stage === "working") return "accent";
  if (stage === "needs_you" || stage === "interrupted" || stage === "blocked") return "warning";
  if (stage === "failed") return "danger";
  if (stage === "done" || stage === "review_ready") return "success";
  return "neutral";
}

export const PA_ATTENTION_KIND_KEY: Record<string, MsgKey> = {
  question: "isla.kindQuestion",
  approval: "isla.kindApproval",
  review: "isla.kindReview",
  blocked: "isla.kindBlocked",
  failed: "isla.kindFailed",
  proactive_candidate: "isla.kindProactiveCandidate",
};

export function paAttentionKindKey(kind: string): MsgKey {
  return PA_ATTENTION_KIND_KEY[kind] ?? "isla.kindQuestion";
}

export const PA_ACTION_KEY: Record<string, MsgKey> = {
  continue: "isla.actionContinue",
  retry: "isla.actionRetry",
  stop: "isla.actionStop",
  done: "isla.actionDone",
  steer: "isla.actionSteer",
};

export const PA_CONTROL_ACTIONS = new Set(["continue", "retry", "stop", "done"]);

export interface PaBoardColumn {
  key: "needs_you" | "working" | "review" | "ended";
  labelKey: MsgKey;
  stages: string[];
}

export const PA_BOARD_COLUMNS: PaBoardColumn[] = [
  {
    key: "needs_you",
    labelKey: "isla.boardNeedsYou",
    stages: ["needs_you", "blocked", "failed", "interrupted"],
  },
  { key: "working", labelKey: "isla.boardWorking", stages: ["queued", "working"] },
  { key: "review", labelKey: "isla.boardReview", stages: ["review_ready"] },
  { key: "ended", labelKey: "isla.boardEnded", stages: ["done", "cancelled"] },
];

export function groupTasksByBoard<T extends { stage: string }>(
  tasks: T[],
): Record<PaBoardColumn["key"], T[]> {
  const out: Record<PaBoardColumn["key"], T[]> = {
    needs_you: [],
    working: [],
    review: [],
    ended: [],
  };
  for (const task of tasks) {
    const column =
      PA_BOARD_COLUMNS.find((item) => item.stages.includes(task.stage)) ??
      PA_BOARD_COLUMNS[2]!;
    out[column.key].push(task);
  }
  return out;
}
