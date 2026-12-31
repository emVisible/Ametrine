import type { MsgKey } from "../i18n";
import type { BuildContextRef } from "../api/build";
import type { PaTaskSpec } from "../api/pa";
import { mergeContextRef } from "./buildContext";

export const UNDERSTANDING_KIND_KEY: Record<string, MsgKey> = {
  architecture: "pa.understandingKindArchitecture",
  invariant: "pa.understandingKindInvariant",
  command: "pa.understandingKindCommand",
  domain_rule: "pa.understandingKindDomainRule",
  gotcha: "pa.understandingKindGotcha",
  failed_attempt: "pa.understandingKindFailedAttempt",
  root_cause: "pa.understandingKindRootCause",
  pattern: "pa.understandingKindPattern",
};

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

export type PaDispatchMode = "auto" | "existing_session" | "new_session" | "new_worktree";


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

export interface WorkspaceChoice {
  id: string;
  name?: string;
  archived?: boolean;
  can_write?: boolean;
  access?: string;
}

export interface ComposerAttachmentRef {
  name: string;
  text: string;
  mime_type?: string;
  size?: number;
}

export type DispatchSpecErrorCode = "workspace_missing" | "workspace_archived" | "goal_required";

export class DispatchSpecError extends Error {
  readonly code: DispatchSpecErrorCode;

  constructor(code: DispatchSpecErrorCode) {
    super(code);
    this.name = "DispatchSpecError";
    this.code = code;
  }
}

export function dispatchErrorMessage(error: unknown, t: (key: MsgKey) => string): string {
  if (error instanceof DispatchSpecError) {
    if (error.code === "workspace_missing") return t("quickDispatch.errorWorkspaceMissing");
    if (error.code === "workspace_archived") return t("quickDispatch.errorWorkspaceArchived");
    if (error.code === "goal_required") return t("workbench.goalRequired");
  }
  return error instanceof Error ? error.message : String(error);
}

/**
 * Composer 一键派发：当前 workspace + 有效模板 + 高级设置 + 当前输入区的引用/附件。
 * 只服务当前输入区，不用于历史提案或旧消息。
 */
export function buildComposerDispatchSpec(input: {
  goal: string;
  workspace: WorkspaceChoice | null;
  templateId?: string | null;
  contextRefs?: BuildContextRef[];
  attachments?: ComposerAttachmentRef[];
  approvalPolicy?: "standard" | "strict";
  dispatchMode?: PaDispatchMode;
  sessionId?: string | null;
  title?: string | null;
  acceptance?: string[];
  origin?: Record<string, unknown>;
}): PaTaskSpec {
  const goal = input.goal.trim();
  if (!goal) throw new DispatchSpecError("goal_required");
  const workspace = input.workspace;
  if (!workspace) throw new DispatchSpecError("workspace_missing");
  if (workspace.archived) throw new DispatchSpecError("workspace_archived");
  let mergedRefs: BuildContextRef[] = [];
  for (const ref of input.contextRefs ?? []) {
    mergedRefs = mergeContextRef(mergedRefs, ref);
  }
  for (const item of input.attachments ?? []) {
    mergedRefs = mergeContextRef(
      mergedRefs,
      {
        type: "attachment",
        name: item.name,
        label: item.name,
        text: item.text,
        mime_type: item.mime_type,
        size: item.size,
      } as BuildContextRef,
    );
  }
  const templateId = input.templateId || null;
  const dispatchMode = input.dispatchMode ?? "auto";
  const origin = input.origin ?? {};
  const source = typeof origin.source === "string" && origin.source ? origin.source : "amy";
  return {
    goal,
    ...(input.title?.trim() ? { title: input.title.trim() } : {}),
    acceptance: input.acceptance ?? [],
    origin: { ...origin, source, workspace_id: workspace.id },
    project_ref: { project_id: workspace.id, workspace_id: workspace.id },
    context_refs: mergedRefs,
    capability_profile: "full",
    model_binding: "build",
    budget: {},
    approval_policy: input.approvalPolicy === "strict" ? "strict" : "standard",
    task_profile: templateId === "deep_research" ? "deep_research" : "standard",
    dispatch_mode: dispatchMode,
    ...(templateId ? { template_id: templateId } : {}),
    ...(dispatchMode === "existing_session" && input.sessionId
      ? { session_id: input.sessionId }
      : {}),
  };
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

/** 提案引用的模板若已被删除，派发回退 standard，不向后端发送失效 id。 */
export function effectiveProposalTemplateId(
  spec: Record<string, unknown>,
  templates?: Array<{ id: string }>,
): string | null {
  const raw = typeof spec.template_id === "string" && spec.template_id ? spec.template_id : null;
  if (!raw) return null;
  if (templates && templates.length > 0 && !templates.some((item) => item.id === raw)) {
    return "standard";
  }
  return raw;
}

/**
 * 历史任务提案派发：只使用提案自身的 workspace/project_ref/context_refs/模板/验收，
 * 不合并当前 composer 的引用、附件或高级设置；目标 workspace 不可用或已归档时抛出明确错误。
 */
export function buildProposalDispatchSpec(input: {
  spec: Record<string, unknown>;
  project?: { id?: string; name?: string } | null;
  workspaces: WorkspaceChoice[];
  allWorkspaces?: WorkspaceChoice[];
  templates?: Array<{ id: string }>;
}): PaTaskSpec {
  const spec = input.spec;
  const goal = String(spec.goal ?? "").trim();
  if (!goal) throw new DispatchSpecError("goal_required");
  const projectRef = asRecord(spec.project_ref);
  const workspaceId = String(
    projectRef.workspace_id || projectRef.project_id || input.project?.id || "",
  ).trim();
  if (!workspaceId) throw new DispatchSpecError("workspace_missing");
  const visible = input.workspaces.find(
    (item) => item.id === workspaceId && !item.archived,
  );
  if (!visible) {
    const known = input.allWorkspaces?.find((item) => item.id === workspaceId);
    if (known?.archived) throw new DispatchSpecError("workspace_archived");
    throw new DispatchSpecError("workspace_missing");
  }
  const templateId = effectiveProposalTemplateId(spec, input.templates);
  const origin = asRecord(spec.origin);
  const rawMode = spec.dispatch_mode;
  const dispatchMode: PaDispatchMode =
    rawMode === "existing_session" ||
    rawMode === "new_session" ||
    rawMode === "new_worktree" ||
    rawMode === "auto"
      ? rawMode
      : "auto";
  const acceptance = Array.isArray(spec.acceptance)
    ? (spec.acceptance as unknown[]).filter((item): item is string => typeof item === "string")
    : [];
  const contextRefs = Array.isArray(spec.context_refs)
    ? (spec.context_refs as BuildContextRef[])
        .filter((item) => Boolean(item))
        .map((item) => ({ ...item }))
    : [];
  const result: PaTaskSpec = {
    goal,
    title: typeof spec.title === "string" && spec.title.trim() ? spec.title.trim() : null,
    acceptance,
    origin: {
      ...origin,
      source: typeof origin.source === "string" && origin.source ? origin.source : "amy",
      workspace_id: visible.id,
    },
    project_ref: { ...projectRef, project_id: visible.id, workspace_id: visible.id },
    context_refs: contextRefs,
    capability_profile: "full",
    model_binding: "build",
    budget: asRecord(spec.budget),
    approval_policy: spec.approval_policy === "strict" ? "strict" : "standard",
    task_profile:
      templateId === "deep_research" || spec.task_profile === "deep_research"
        ? "deep_research"
        : "standard",
    dispatch_mode: dispatchMode,
    ...(templateId ? { template_id: templateId } : {}),
    ...(dispatchMode === "existing_session" &&
    typeof spec.session_id === "string" &&
    spec.session_id
      ? { session_id: spec.session_id }
      : {}),
  };
  if (typeof spec.deliverable_preset === "string" && spec.deliverable_preset) {
    result.deliverable_preset = spec.deliverable_preset;
  }
  if (spec.network && typeof spec.network === "object") {
    result.network = spec.network as PaTaskSpec["network"];
  }
  return result;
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
  start: "amy.actionStart",
  continue: "amy.actionContinue",
  retry: "amy.actionRetry",
  stop: "amy.actionStop",
  done: "amy.actionDone",
  steer: "amy.actionSteer",
};

export const PA_CONTROL_ACTIONS = new Set(["start", "continue", "retry", "stop", "done"]);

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

export interface UnderstandingDraftClaim {
  kind: string;
  text: string;
  status?: string;
  stale?: boolean;
  verification?: string;
  scope?: { type?: string; value?: string };
  updated_at?: string | null;
  evidence?: {
    type?: string;
    path?: string;
    ref?: string;
    note?: string;
    log_id?: number | null;
  }[];
}

/**
 * 把「已确认且未过期」的项目理解拼成给 Amy 的起草提示。
 * 只带入 active + fresh 的条目（候选/过期/撤回不进草稿上下文），并附带证据路径，
 * 让「基于理解起草」保持可核对而不是把全部项目状态倾倒给模型。
 */
export function buildUnderstandingDraftPrompt(input: {
  projectName?: string;
  claims: UnderstandingDraftClaim[];
  maxClaims?: number;
  kindLabel?: (kind: string) => string;
}): string | null {
  const maxClaims = Math.max(1, Math.min(input.maxClaims ?? 20, 40));
  const active = input.claims
    .filter((claim) => claim.status === "active" && !claim.stale && claim.text.trim())
    .slice(0, maxClaims);
  if (active.length === 0) return null;
  const lines = active.map((claim, index) => {
    const label = input.kindLabel ? input.kindLabel(claim.kind) : claim.kind;
    const sources = (claim.evidence ?? [])
      .map((item) => item.path || item.ref || item.note || (item.log_id != null ? `#${item.log_id}` : item.type || ""))
      .filter(Boolean)
      .slice(0, 3)
      .join("、");
    const meta: string[] = [];
    if (claim.verification) meta.push(`验证：${claim.verification}`);
    if (sources) meta.push(`依据：${sources}`);
    const suffix = meta.length ? `（${meta.join("；")}）` : "";
    return `${index + 1}. [${label}] ${claim.text.trim()}${suffix}`;
  });
  const name = input.projectName?.trim() || "当前项目";
  return [
    `请基于「${name}」的已确认项目理解起草一份简报草稿（Markdown，简洁）：`,
    "- 先列已确认的事实/决策/约束，并保留依据；",
    "- 单独列出不确定或待验证项，不要编造；",
    "- 最后给出下一步建议。",
    "",
    `已确认理解（${active.length} 条）：`,
    ...lines,
  ].join("\n");
}

export interface ProjectSnapshotInput {
  projectName: string;
  projectSlug?: string;
  brief: string;
  claims: UnderstandingDraftClaim[];
  state?: {
    focus?: string;
    decisions?: { text: string }[];
    constraints?: { text: string }[];
    open_loops?: { text: string }[];
    next_steps?: { text: string }[];
  };
  exportedAt?: string;
  maxClaims?: number;
  maxStateItems?: number;
}

/**
 * 生成可客户端加密的项目快照（e2ee_space 项目合同只传这个密文载荷）。
 * 只纳入 active + fresh 的理解，证据只保留来源标识（path/ref/note/type），
 * 不包含工作区绝对路径、候选、过期条目或原始文件内容。
 */
export function buildProjectSnapshot(input: ProjectSnapshotInput): string {
  const maxClaims = Math.max(1, Math.min(input.maxClaims ?? 50, 100));
  const maxState = Math.max(1, Math.min(input.maxStateItems ?? 20, 50));
  const claims = input.claims
    .filter((claim) => claim.status === "active" && !claim.stale && claim.text.trim())
    .slice(0, maxClaims)
    .map((claim) => ({
      kind: claim.kind,
      text: claim.text.trim(),
      scope: claim.scope ?? null,
      verification: claim.verification ?? "inferred",
      evidence: (claim.evidence ?? []).slice(0, 8).map((item) => ({
        ...(item.type ? { type: item.type } : {}),
        ...(item.path ? { path: item.path } : {}),
        ...(item.ref ? { ref: item.ref } : {}),
        ...(item.note ? { note: item.note } : {}),
        ...(item.log_id != null ? { log_id: item.log_id } : {}),
      })),
      updated_at: claim.updated_at ?? null,
    }));
  const entries = (items?: { text: string }[]) =>
    (items ?? [])
      .map((item) => item.text?.trim())
      .filter(Boolean)
      .slice(0, maxState);
  return JSON.stringify(
    {
      schema: "ametrine.project_snapshot.v1",
      exported_at: input.exportedAt ?? new Date().toISOString(),
      project: {
        name: input.projectName,
        ...(input.projectSlug ? { slug: input.projectSlug } : {}),
      },
      brief: (input.brief ?? "").trim(),
      understanding: claims,
      state: {
        focus: (input.state?.focus ?? "").trim(),
        decisions: entries(input.state?.decisions),
        constraints: entries(input.state?.constraints),
        open_loops: entries(input.state?.open_loops),
        next_steps: entries(input.state?.next_steps),
      },
    },
    null,
    2,
  );
}

export type ApprovalRisk = "delete" | "network" | "exec" | "write" | "read" | "unknown";

function approvalArguments(input: { arguments?: unknown }): {
  command: string;
  raw: string;
} {
  const args = input.arguments;
  if (args && typeof args === "object" && !Array.isArray(args)) {
    const obj = args as Record<string, unknown>;
    const command = typeof obj.command === "string" ? obj.command : "";
    return { command, raw: JSON.stringify(obj).toLowerCase().slice(0, 4000) };
  }
  if (typeof args === "string") return { command: args, raw: args.toLowerCase().slice(0, 4000) };
  return { command: "", raw: JSON.stringify(args ?? "").toLowerCase().slice(0, 4000) };
}

/**
 * 把审批请求粗分成风险类别，仅用于 UI 提示，不参与后端授权决策。
 * 规则保守：不能确定的归为 unknown，绝不把未知动作标成只读。
 */
export function classifyApprovalRisk(input: {
  name?: string;
  summary?: string;
  arguments?: unknown;
}): ApprovalRisk {
  const name = String(input.name ?? "").toLowerCase();
  const summary = String(input.summary ?? "").toLowerCase();
  const { command, raw } = approvalArguments(input);
  const haystack = `${name} ${summary} ${raw}`;

  if (
    /(^|[\s;&|])(rm|rmdir|unlink|shred)\s/.test(command) ||
    /rm\s+-[a-z]*[rf]/.test(command) ||
    /\b(drop\s+table|truncate\s+table|delete\s+from|destroy|purge)\b/.test(haystack) ||
    /(delete|remove|destroy|drop|truncate|wipe)/.test(name)
  ) {
    return "delete";
  }
  if (
    /(^|[\s;&|])(curl|wget|ssh|scp|nc|netcat|ftp|telnet)\s/.test(command) ||
    /\b(fetch|axios|httpx|requests\.(get|post|put|delete))\b/.test(haystack) ||
    /https?:\/\//.test(haystack) ||
    /(fetch|http|network|download|upload|browser|web_search|websearch)/.test(name)
  ) {
    return "network";
  }
  if (command) {
    if (
      /(^|[^<])>{1,2}\s*\S/.test(command) ||
      /(^|[\s;&|])(tee|mv|cp|mkdir|touch|chmod|chown|ln|sed\s+-i)\s/.test(command) ||
      /\b(git\s+(commit|push|reset|checkout|apply|merge)|npm\s+(install|uninstall)|pip\s+install|apt(-get)?\s+install)\b/.test(command)
    ) {
      return "write";
    }
    if (
      /^\s*(ls|cat|head|tail|grep|rg|find|pwd|stat|file|wc|du|df|tree|which|whoami|env)\b/.test(command) ||
      /^\s*git\s+(status|diff|log|show|branch)\b/.test(command)
    ) {
      return "read";
    }
    return "exec";
  }
  if (/(write|edit|patch|create|update|append|replace|move|rename|copy|save|mkdir)/.test(name)) {
    return "write";
  }
  if (/(read|list|view|grep|search|find|glob|stat|head|tail|ls|cat)/.test(name)) {
    return "read";
  }
  if (/(bash|shell|exec|terminal|command|run)/.test(name)) {
    return "exec";
  }
  return "unknown";
}

export type AttentionReceiptOutcome =
  | "allowed-once"
  | "rejected"
  | "cancelled"
  | "answered"
  | "expired"
  | "unknown";

export function attentionReceiptOutcome(item: {
  kind?: string;
  status?: string;
  response?: Record<string, unknown> | null;
}): AttentionReceiptOutcome {
  const response = item.response ?? {};
  const rawOutcome = typeof response.outcome === "string" ? response.outcome : "";
  if (rawOutcome === "allowed-once" || rawOutcome === "rejected" || rawOutcome === "cancelled") {
    return rawOutcome;
  }
  if (item.status === "expired") return "expired";
  if (item.status === "cancelled") return "cancelled";
  if (item.status === "answered") return "answered";
  return "unknown";
}

export function formatResponseSeconds(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return "—";
  if (seconds < 1) return "<1s";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const minutes = seconds / 60;
  if (minutes < 60) return `${minutes.toFixed(1)}m`;
  return `${(minutes / 60).toFixed(1)}h`;
}
