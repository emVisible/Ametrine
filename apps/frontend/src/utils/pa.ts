import type { MsgKey } from "../i18n";
import type { BuildContextRef } from "../api/build";
import type { MemoryRecallItem, PaTaskNetwork, PaTaskSpec } from "../api/pa";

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

export const DEFAULT_TASK_ACCEPTANCE = [
  "完成用户目标并回报结果",
  "说明验证方式与产出",
];

export type PaDispatchMode = "auto" | "existing_session" | "new_session" | "new_worktree";

export interface TaskCreateDraft {
  goal: string;
  title: string;
  acceptanceText: string;
  projectId: string;
  preset: string;
  approvalPolicy: "standard" | "strict";
  contextRefs?: BuildContextRef[];
  dispatchMode?: PaDispatchMode;
  sessionId?: string | null;
}

export function projectSyncText(
  sync: { pending_jobs?: number; running_jobs?: number } | null | undefined,
  t: (key: MsgKey) => string,
): string {
  const pending = (sync?.pending_jobs ?? 0) + (sync?.running_jobs ?? 0);
  return pending > 0
    ? t("build.paSyncPending").replace("{n}", String(pending))
    : t("build.paSynced");
}

export type ProjectEntryKind =
  | "note"
  | "decision"
  | "constraint"
  | "open_loop"
  | "next_step";

/** 项目状态条目提交 payload；空文本返回 null，由调用方阻止提交。 */
export function buildProjectEntryPayload(
  kind: ProjectEntryKind,
  text: string,
): { kind: ProjectEntryKind; text: string } | null {
  const clean = text.trim();
  if (!clean) return null;
  return { kind, text: clean.slice(0, 4000) };
}

export const PA_DISPATCH_MODES: {
  id: PaDispatchMode;
  labelKey: string;
  hintKey: string;
}[] = [
  { id: "auto", labelKey: "workbench.dispatchAuto", hintKey: "workbench.dispatchAutoHint" },
  { id: "existing_session", labelKey: "workbench.dispatchExisting", hintKey: "workbench.dispatchExistingHint" },
  { id: "new_session", labelKey: "workbench.dispatchNew", hintKey: "workbench.dispatchNewHint" },
  { id: "new_worktree", labelKey: "workbench.dispatchWorktree", hintKey: "workbench.dispatchWorktreeHint" },
];

export function memoryRecallKey(item: MemoryRecallItem): string {
  return item.memory_id || item.event_id;
}

/** 勾选的召回记忆 → 上下文引用；Memory Core 用 memory_item，旧账本用 personal_quote。 */
export function memoryRecallRefs(
  items: MemoryRecallItem[],
  excluded: Iterable<string> = [],
): BuildContextRef[] {
  const skipped = new Set(excluded);
  return items
    .filter((item) => !skipped.has(memoryRecallKey(item)))
    .map((item) =>
      item.memory_id
        ? {
            type: "memory_item",
            memory_id: item.memory_id,
            label: item.excerpt,
          }
        : {
            type: "personal_quote",
            event_id: item.event_id,
            label: item.excerpt,
          },
    );
}

/** 工作台新建任务表单 → POST /api/pa/tasks 的纯映射；不携带网络等危险自定义。 */
export function buildTaskCreateSpec(draft: TaskCreateDraft): PaTaskSpec | null {
  const goal = draft.goal.trim();
  if (!goal) return null;
  const acceptance = draft.acceptanceText
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  return {
    goal,
    title: draft.title.trim() || null,
    acceptance: acceptance.length ? acceptance : [...DEFAULT_TASK_ACCEPTANCE],
    origin: { source: "workbench" },
    project_ref: draft.projectId.trim()
      ? { project_id: draft.projectId.trim() }
      : {},
    context_refs: draft.contextRefs ?? [],
    capability_profile: "full",
    model_binding: "build",
    budget: {},
    approval_policy: draft.approvalPolicy === "strict" ? "strict" : "standard",
    deliverable_preset: (draft.preset || "standard").trim(),
    dispatch_mode: draft.dispatchMode || "auto",
    ...(draft.dispatchMode === "existing_session" && draft.sessionId
      ? { session_id: draft.sessionId }
      : {}),
  };
}

/** 确认 TaskSpec 时写回的字段（纯函数，便于核对本地引用随任务提交）。 */
export function confirmedTaskSpec(
  spec: PaTaskSpec,
  contextRefs: BuildContextRef[],
  projectId: string,
  preset: string,
  network: PaTaskNetwork | null | undefined,
  dispatch?: { mode?: PaDispatchMode; sessionId?: string | null },
): PaTaskSpec {
  const next: PaTaskSpec = {
    ...spec,
    context_refs: contextRefs,
    project_ref: { ...spec.project_ref, project_id: projectId || undefined },
    deliverable_preset: preset,
    ...(dispatch?.mode ? { dispatch_mode: dispatch.mode } : {}),
  };
  if (dispatch?.mode === "existing_session" && dispatch.sessionId) {
    next.session_id = dispatch.sessionId;
  } else if (dispatch) {
    delete next.session_id;
  }
  if (network) next.network = network;
  else delete next.network;
  return next;
}

export interface PaMemorySnapshotItem {
  event_id: string;
  excerpt: string;
  hash?: string;
  kind?: string;
  date?: string;
  actor?: string;
}

/** 任务详情里的「依据的记忆」：优先读创建时固化的 memory_snapshot，旧任务回退到 personal_quote 引用。 */
export function memorySnapshotItems(task: {
  meta?: Record<string, unknown>;
  context_refs?: BuildContextRef[];
}): PaMemorySnapshotItem[] {
  const out: PaMemorySnapshotItem[] = [];
  const raw = task.meta?.memory_snapshot;
  if (Array.isArray(raw)) {
    for (const item of raw) {
      if (!item || typeof item !== "object") continue;
      const row = item as Record<string, unknown>;
      const eventId =
        (typeof row.event_id === "string" && row.event_id) ||
        (typeof row.memory_id === "string" ? row.memory_id : "");
      if (!eventId) continue;
      out.push({
        event_id: eventId,
        excerpt: typeof row.excerpt === "string" ? row.excerpt : "",
        hash: typeof row.hash === "string" ? row.hash : undefined,
        kind: typeof row.kind === "string" ? row.kind : undefined,
        date: typeof row.date === "string" ? row.date : undefined,
        actor: typeof row.actor === "string" ? row.actor : undefined,
      });
    }
  }
  if (out.length > 0) return out;
  for (const ref of task.context_refs ?? []) {
    if (ref?.type !== "personal_quote" && ref?.type !== "memory_item") continue;
    const eventId = ref.memory_id || ref.event_id || "";
    if (!eventId) continue;
    out.push({
      event_id: eventId,
      excerpt:
        ref.label &&
        !ref.label.startsWith("个人原话") &&
        !ref.label.startsWith("记忆")
          ? ref.label
          : "",
    });
  }
  return out;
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
