import type { MsgKey } from "../i18n";
import type { BuildContextRef } from "../api/build";
import type { PaTaskNetwork, PaTaskSpec } from "../api/pa";

export const PA_STAGE_KEY: Record<string, MsgKey> = {
  queued: "amy.stageQueued",
  working: "amy.stageWorking",
  needs_you: "amy.stageNeedsYou",
  blocked: "amy.stageBlocked",
  failed: "amy.stageFailed",
  interrupted: "amy.stageInterrupted",
  review_ready: "amy.stageReviewReady",
  done: "amy.stageDone",
  cancelled: "amy.stageCancelled",
};

export function paStageKey(stage: string): MsgKey {
  return PA_STAGE_KEY[stage] ?? "amy.stageQueued";
}

export const PA_STAGE_DETAIL_KEY: Record<string, MsgKey> = {
  review: "amy.stageDetailReview",
  delivery: "amy.stageDetailDelivery",
  recovering: "amy.stageDetailRecovering",
  pr: "amy.stageDetailPr",
  answer: "amy.stageDetailAnswer",
  approval: "amy.stageDetailApproval",
};

export function paStageDetailKey(detail?: string): MsgKey | null {
  if (!detail) return null;
  return PA_STAGE_DETAIL_KEY[detail] ?? null;
}

/** 已知 stage_detail 显示本地化文案；未知原值照实展示，不隐藏也不冒充。 */
export function paStageDetailText(
  detail: string | undefined,
  t: (key: MsgKey) => string,
): string {
  if (!detail) return "";
  const key = paStageDetailKey(detail);
  return key ? t(key) : detail;
}

export const PA_REPORT_STATE_KEY: Record<string, MsgKey> = {
  progress: "amy.reportProgress",
  waiting: "amy.reportWaiting",
  ready: "amy.reportReady",
  blocked: "amy.reportBlocked",
  failed: "amy.reportFailed",
  dropped: "amy.reportDropped",
};

export function paReportStateKey(state?: string): MsgKey | null {
  if (!state) return null;
  return PA_REPORT_STATE_KEY[state] ?? null;
}

/** 已知报告状态显示本地化文案；未知状态保留后端原值，避免误标成「进行中」。 */
export function paReportStateText(
  state: string | undefined,
  t: (key: MsgKey) => string,
): string {
  if (!state) return "";
  const key = paReportStateKey(state);
  return key ? t(key) : state;
}

/** 确认 TaskSpec 时写回的字段（纯函数，便于核对本地引用随任务提交）。 */
export function confirmedTaskSpec(
  spec: PaTaskSpec,
  contextRefs: BuildContextRef[],
  projectId: string,
  preset: string,
  network: PaTaskNetwork | null | undefined,
): PaTaskSpec {
  const next: PaTaskSpec = {
    ...spec,
    context_refs: contextRefs,
    project_ref: { ...spec.project_ref, project_id: projectId || undefined },
    deliverable_preset: preset,
  };
  if (network) next.network = network;
  else delete next.network;
  return next;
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
  question: "amy.kindQuestion",
  approval: "amy.kindApproval",
  review: "amy.kindReview",
  blocked: "amy.kindBlocked",
  failed: "amy.kindFailed",
  proactive_candidate: "amy.kindProactiveCandidate",
};

export function paAttentionKindKey(kind: string): MsgKey {
  return PA_ATTENTION_KIND_KEY[kind] ?? "amy.kindQuestion";
}

const STANDARD_DELIVERY_PRESET: { id: string; labelKey: MsgKey; hintKey: MsgKey } = {
  id: "standard",
  labelKey: "amy.deliveryPresetStandard",
  hintKey: "amy.deliveryPresetStandardHint",
};

export const PA_DELIVERY_PRESETS: {
  id: string;
  labelKey: MsgKey;
  hintKey: MsgKey;
}[] = [
  STANDARD_DELIVERY_PRESET,
  {
    id: "code_change",
    labelKey: "amy.deliveryPresetCode",
    hintKey: "amy.deliveryPresetCodeHint",
  },
  {
    id: "report",
    labelKey: "amy.deliveryPresetReport",
    hintKey: "amy.deliveryPresetReportHint",
  },
];

export function paDeliveryPreset(id?: string | null) {
  return PA_DELIVERY_PRESETS.find((item) => item.id === id) ?? STANDARD_DELIVERY_PRESET;
}

export function paDeliveryPresetLabel(
  id: string | undefined | null,
  t: (key: MsgKey) => string,
): string {
  const found = PA_DELIVERY_PRESETS.find((item) => item.id === id);
  return found ? t(found.labelKey) : id || t("amy.deliveryPresetStandard");
}

export const PA_ACTION_KEY: Record<string, MsgKey> = {
  continue: "amy.actionContinue",
  retry: "amy.actionRetry",
  stop: "amy.actionStop",
  done: "amy.actionDone",
  steer: "amy.actionSteer",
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
    labelKey: "amy.boardNeedsYou",
    stages: ["needs_you", "blocked", "failed", "interrupted"],
  },
  { key: "working", labelKey: "amy.boardWorking", stages: ["queued", "working"] },
  { key: "review", labelKey: "amy.boardReview", stages: ["review_ready"] },
  { key: "ended", labelKey: "amy.boardEnded", stages: ["done", "cancelled"] },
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
