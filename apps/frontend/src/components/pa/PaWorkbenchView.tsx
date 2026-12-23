import type {
  PaAttention,
  PaAttentionRespond,
  PaHealth,
  PaTask,
  PaTaskEvent,
} from "../../api/pa";
import { useI18n } from "../../i18n/context";
import { networkSummary } from "../../utils/amy";
import { contextRefLabel, contextRefSecondary } from "../../utils/buildContext";
import {
  PA_ACTION_KEY,
  PA_CONTROL_ACTIONS,
  PA_BOARD_COLUMNS,
  groupTasksByBoard,
  memorySnapshotItems,
  paStageDetailText,
  paStageKey,
} from "../../utils/pa";
import { AttentionCard } from "./AttentionCard";
import { PaHealthBanner } from "./PaHealthBanner";
import { PreflightFindings } from "./PreflightFindings";

export function PaWorkbenchView({
  tasks,
  health,
  selected = null,
  events = [],
  busy = false,
  onSelect,
  onControl,
  onRespond,
}: {
  tasks: PaTask[];
  health?: PaHealth | null;
  selected?: PaTask | null;
  events?: PaTaskEvent[];
  busy?: boolean;
  onSelect?: (id: string) => void;
  onControl?: (
    id: string,
    action: "continue" | "retry" | "stop" | "done",
    meta?: Record<string, unknown>,
  ) => void;
  onRespond?: (id: string, body: PaAttentionRespond) => void;
}) {
  const { t } = useI18n();
  const board = groupTasksByBoard(tasks);
  const worker = health?.items.find((item) => item.key === "worker");
  const actions = (selected?.allowed_actions ?? []).filter((action) =>
    PA_CONTROL_ACTIONS.has(action),
  ) as ("continue" | "retry" | "stop" | "done")[];
  // 交付前检查有发现时，通用「完成」会被后端 409 拦下；完成入口收口到检查清单里的显式忽略按钮。
  const preflightBlocked =
    !!selected?.preflight &&
    !selected.preflight.ok &&
    (selected.preflight.findings?.length ?? 0) > 0;
  const visibleActions = actions.filter(
    (action) => !(action === "done" && preflightBlocked),
  );
  const pendingAttentions: PaAttention[] = (selected?.attentions ?? []).filter(
    (item) => item.status === "pending",
  );
  if (selected?.pending_attention && !pendingAttentions.some((a) => a.id === selected.pending_attention?.id)) {
    pendingAttentions.unshift(selected.pending_attention);
  }
  const timeline = events.length > 0 ? events : selected?.events ?? [];
  const evidence = selected?.evidence ?? [];
  const memoryItems = selected ? memorySnapshotItems(selected) : [];
  const explicitRefs = (selected?.context_refs ?? []).filter(
    (ref) => ref.type !== "personal_quote",
  );
  const contextTruncated =
    Boolean(selected?.context_truncated) ||
    (selected?.context_refs ?? []).some((ref) => ref.truncated);
  const stageDetailLabel = paStageDetailText(selected?.stage_detail, t);

  return (
    <div className="space-y-4">
      {health && <PaHealthBanner items={health.items} />}
      <div className="flex flex-wrap items-center gap-3 text-[10px] text-ink-subtle">
        {worker && <span className="font-mono">{worker.detail}</span>}
        <span className="font-mono">
          {t("amy.attentionTitle")} ·{" "}
          {health?.items.find((item) => item.key === "attention")?.detail ?? "—"}
        </span>
      </div>

      <div className="grid gap-3 lg:grid-cols-4">
        {PA_BOARD_COLUMNS.map((column) => (
          <section key={column.key} className="min-w-0" data-testid={`board-${column.key}`}>
            <div className="mb-1.5 flex items-center gap-2">
              <h2 className="a-section-title">{t(column.labelKey)}</h2>
              <span className="a-badge border-line bg-surface text-ink-muted tnum">
                {board[column.key].length}
              </span>
            </div>
            <div className="space-y-2">
              {board[column.key].map((task) => (
                <button
                  key={task.id}
                  type="button"
                  onClick={() => onSelect?.(task.id)}
                  className={`w-full rounded-[--radius-md] border p-2.5 text-left transition-colors ${
                    selected?.id === task.id
                      ? "border-accent/60 bg-surface-sunken"
                      : "border-line-subtle bg-surface hover:border-line"
                  }`}
                >
                  <div className="truncate text-[11px] font-medium text-ink">
                    {task.title}
                  </div>
                  <div className="mt-0.5 flex items-center gap-2 text-[10px] text-ink-subtle">
                    <span>{t(paStageKey(task.stage))}</span>
                    {task.latest_report?.summary && (
                      <span className="min-w-0 flex-1 truncate">
                        · {task.latest_report.summary}
                      </span>
                    )}
                  </div>
                </button>
              ))}
            </div>
          </section>
        ))}
      </div>

      {selected ? (
        <section className="a-card p-3.5" data-testid="pa-workbench-detail">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="min-w-0 flex-1 truncate text-[--text-sm] font-semibold text-ink">
              {t("amy.detailTitle")} · {selected.title}
            </h2>
            <span className="font-mono text-[10px] text-ink-subtle">
              {t(paStageKey(selected.stage))}
              {stageDetailLabel ? ` · ${stageDetailLabel}` : ""}
            </span>
          </div>
          <p className="mt-1.5 whitespace-pre-wrap text-[11px] text-ink-muted">
            {selected.goal}
          </p>
          <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-ink-subtle">
            <span>{String(selected.project_ref?.project_name ?? selected.project_ref?.project_id ?? "—")}</span>
            <span>
              {t("amy.promptRevLabel", {
                version: selected.prompt_revision != null ? String(selected.prompt_revision) : "—",
              })}
            </span>
            <span>{selected.model_binding} · {selected.capability_profile}</span>
            <span>
              {t("amy.networkLine", {
                value: selected.network
                  ? networkSummary(selected.network, t)
                  : t("amy.netInherit"),
              })}
            </span>
            {selected.build_session_id && (
              <a href={`/build/${selected.build_session_id}`} className="text-accent-ink hover:underline">
                {t("amy.backToBuild")}
              </a>
            )}
          </div>

          {memoryItems.length > 0 && (
            <div
              className="mt-3 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2"
              data-testid="pa-memory-basis"
            >
              <div className="text-[10px] text-ink-subtle">
                {t("amy.memoryBasisLabel")}
              </div>
              <ul className="mt-1 space-y-1">
                {memoryItems.map((item) => (
                  <li
                    key={item.event_id}
                    className="text-[11px] leading-relaxed text-ink-muted"
                  >
                    <span className="font-mono text-[10px] text-ink-subtle">
                      {item.event_id}
                    </span>
                    {item.date && (
                      <span className="ml-1.5 text-[10px] text-ink-subtle">
                        {item.date}
                      </span>
                    )}
                    {item.excerpt ? <span> · {item.excerpt}</span> : null}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {explicitRefs.length > 0 && (
            <div
              className="mt-3 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2"
              data-testid="pa-explicit-context"
            >
              <div className="text-[10px] text-ink-subtle">
                {t("amy.contextLabel")}
              </div>
              <ul className="mt-1 space-y-1">
                {explicitRefs.map((ref, index) => (
                  <li
                    key={`${ref.type}-${index}`}
                    className="text-[11px] leading-relaxed text-ink-muted"
                  >
                    <span>{contextRefLabel(ref)}</span>
                    {ref.truncated && (
                      <span className="ml-1.5 text-warning">
                        · {t("build.refTruncated")}
                      </span>
                    )}
                    {contextRefSecondary(ref) && (
                      <span className="ml-1.5 font-mono text-[10px] text-ink-subtle">
                        {contextRefSecondary(ref)}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {contextTruncated && (
            <p
              className="mt-2 text-[10px] leading-relaxed text-warning"
              data-testid="pa-context-truncated"
            >
              {t("amy.contextTruncatedHint")}
            </p>
          )}

          <PreflightFindings
            preflight={selected.preflight}
            busy={busy}
            onWaive={
              onControl && actions.includes("done")
                ? () =>
                    onControl(selected.id, "done", {
                      preflight_override_reason: t("amy.preflightOverrideReason"),
                    })
                : undefined
            }
          />

          <div className="mt-3 flex flex-wrap gap-2">
            {onControl &&
              visibleActions.map((action) => (
                <button
                  key={action}
                  type="button"
                  className={`a-btn !py-1 text-[11px] ${
                    action === "stop" ? "a-btn-outline text-danger" : "a-btn-primary"
                  }`}
                  disabled={busy}
                  onClick={() => onControl(selected.id, action)}
                >
                  {t(PA_ACTION_KEY[action] ?? "amy.actionContinue")}
                </button>
              ))}
          </div>

          {selected.latest_report && (
            <div className="mt-3 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2">
              <div className="text-[10px] text-ink-subtle">{t("amy.reportLabel")}</div>
              <p className="mt-0.5 whitespace-pre-wrap text-[11px] text-ink-muted">
                {selected.latest_report.summary}
              </p>
              {Object.keys(selected.latest_report.usage ?? {}).length > 0 && (
                <div className="mt-1 font-mono text-[10px] text-ink-subtle">
                  {t("amy.usageLabel")}: {JSON.stringify(selected.latest_report.usage)}
                </div>
              )}
            </div>
          )}

          {pendingAttentions.length > 0 && (
            <div className="mt-3 space-y-2">
              {pendingAttentions.map((attention) => (
                <AttentionCard
                  key={attention.id}
                  attention={attention}
                  busy={busy}
                  onRespond={(body) => onRespond?.(attention.id, body)}
                />
              ))}
            </div>
          )}

          <div className="mt-3 grid gap-3 md:grid-cols-2">
            <div>
              <h3 className="a-section-title mb-1.5">{t("amy.evidenceLabel")}</h3>
              {evidence.length === 0 ? (
                <p className="text-[11px] text-ink-subtle">—</p>
              ) : (
                <ul className="space-y-1">
                  {evidence.map((item) => (
                    <li key={item.id} className="text-[11px] text-ink-muted">
                      <span className="font-mono text-[10px] text-ink-subtle">
                        {item.kind}
                      </span>{" "}
                      {item.summary || item.ref || item.hash}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <h3 className="a-section-title mb-1.5">{t("amy.timelineLabel")}</h3>
              <ol className="max-h-48 space-y-1 overflow-y-auto">
                {timeline.map((event) => (
                  <li key={event.seq} className="flex gap-2 text-[10px] text-ink-muted">
                    <span className="w-6 shrink-0 text-right font-mono text-ink-subtle">
                      {event.seq}
                    </span>
                    <span className="font-mono">{event.type}</span>
                  </li>
                ))}
              </ol>
            </div>
          </div>
        </section>
      ) : (
        <p className="text-[11px] text-ink-subtle">{t("amy.noTaskSelected")}</p>
      )}
    </div>
  );
}
