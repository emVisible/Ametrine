import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { paAPI, type PaAttentionRespond } from "../../api/pa";
import { PaWorkbenchView } from "../pa/PaWorkbenchView";
import { AttentionCard } from "../pa/AttentionCard";
import { PageHeader, Panel } from "../ui";
import { PlusIcon } from "../icons";
import { ErrorNotice } from "../chat";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import { useToast } from "../../hooks/useToast";
import {
  attentionReceiptOutcome,
  formatResponseSeconds,
  paAttentionKindKey,
  type AttentionReceiptOutcome,
} from "../../utils/pa";

const RECEIPT_OUTCOME_KEY: Record<AttentionReceiptOutcome, MsgKey> = {
  "allowed-once": "amy.receiptAllowedOnce",
  rejected: "amy.receiptRejected",
  cancelled: "amy.receiptCancelled",
  answered: "amy.receiptAnswered",
  expired: "amy.receiptExpired",
  unknown: "amy.receiptUnknown",
};

const RECEIPT_TONE: Record<AttentionReceiptOutcome, string> = {
  "allowed-once": "text-success",
  rejected: "text-danger",
  cancelled: "text-ink-subtle",
  answered: "text-accent-ink",
  expired: "text-warning",
  unknown: "text-ink-subtle",
};

export function AmyWorkbench() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const tasks = useQuery({
    // limit 进 key：与工作流的 50 条分开缓存，避免同 key 不同参数互相覆盖
    queryKey: ["pa", "tasks", 100],
    queryFn: () => paAPI.listTasks({ limit: 100 }),
    refetchInterval: 2500,
  });
  const health = useQuery({
    queryKey: ["pa", "health"],
    queryFn: paAPI.health,
    refetchInterval: 10_000,
  });
  const items = useMemo(() => tasks.data?.items ?? [], [tasks.data]);
  const activeId = selectedId ?? items[0]?.id ?? null;
  const detail = useQuery({
    queryKey: ["pa", "task", activeId],
    queryFn: () => paAPI.getTask(activeId!),
    enabled: !!activeId,
    refetchInterval: 2500,
  });
  const timeline = useQuery({
    queryKey: ["pa", "timeline", activeId],
    queryFn: () => paAPI.timeline(activeId!, { limit: 100 }),
    enabled: !!activeId,
    refetchInterval: 2500,
  });
  const pendingAttention = useQuery({
    queryKey: ["pa", "attention", "pending", "workbench"],
    queryFn: () => paAPI.listAttention({ status: "pending", limit: 100 }),
    refetchInterval: 2500,
  });
  const attentionSummary = useQuery({
    queryKey: ["pa", "attention", "summary", "workbench"],
    queryFn: () => paAPI.attentionSummary({ days: 7, receipts_limit: 20 }),
    refetchInterval: 5000,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "task"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "timeline"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "health"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "attention"] });
  };
  const control = useMutation({
    mutationFn: ({
      id,
      action,
      meta,
    }: {
      id: string;
      action: "start" | "continue" | "retry" | "stop" | "done";
      meta?: Record<string, unknown>;
    }) => paAPI.controlTask(id, { action, meta }),
    onSuccess: () => invalidate(),
    onError: (error: Error) =>
      toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });
  const respond = useMutation({
    mutationFn: ({ id, body }: { id: string; body: PaAttentionRespond }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => invalidate(),
    onError: (error: Error) =>
      toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });
  const respondAttention = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Parameters<typeof paAPI.respondAttention>[1] }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => invalidate(),
    onError: (error: Error) =>
      toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });
  const attentionItems = pendingAttention.data?.items ?? [];
  const summaryMetrics = attentionSummary.data?.metrics;
  const receipts = attentionSummary.data?.receipts ?? [];

  const openCreate = () => {
    navigate("/amy?thread=new");
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title={t("page.workbench")}
        description={t("amy.workbenchDesc")}
        actions={
          <button
            type="button"
            className="a-btn a-btn-primary"
            onClick={openCreate}
          >
            <PlusIcon className="h-4 w-4" />
            {t("workbench.createButton")}
          </button>
        }
      />
      {tasks.isError && (
        <ErrorNotice
          message={(tasks.error as Error).message}
          onRetry={() => tasks.refetch()}
        />
      )}
      {detail.isError && (
        <ErrorNotice message={(detail.error as Error).message} />
      )}
      <Panel
        title={t("amy.projectAttentionTitle")}
        description={t("amy.projectAttentionEmpty")}
        bodyClass="space-y-2.5 px-4 py-3"
      >
        {summaryMetrics && (
          <p
            className="text-[10px] leading-relaxed text-ink-subtle"
            data-testid="attention-metrics"
          >
            {t("amy.attentionMetrics", {
              pending: summaryMetrics.pending_total,
              days: attentionSummary.data?.window_days ?? 7,
              resolved: summaryMetrics.resolved_window,
              allowed: summaryMetrics.approval_outcomes_window["allowed-once"],
              rejected: summaryMetrics.approval_outcomes_window.rejected,
              cancelled: summaryMetrics.approval_outcomes_window.cancelled,
              median: formatResponseSeconds(
                summaryMetrics.median_approval_response_seconds_window,
              ),
            })}
          </p>
        )}
        {pendingAttention.isError ? (
          <ErrorNotice
            message={(pendingAttention.error as Error).message}
            onRetry={() => void pendingAttention.refetch()}
          />
        ) : attentionItems.length === 0 ? (
          <p className="text-[11px] text-ink-subtle">{t("amy.projectAttentionEmpty")}</p>
        ) : (
          attentionItems.map((item) => (
            <AttentionCard
              key={item.id}
              attention={item}
              busy={respondAttention.isPending}
              onRespond={(body) => respondAttention.mutate({ id: item.id, body })}
            />
          ))
        )}
        {receipts.length > 0 && (
          <div
            className="space-y-1.5 border-t border-line-subtle pt-2"
            data-testid="attention-receipts"
          >
            <p className="text-[11px] font-medium text-ink-muted">
              {t("amy.receiptsTitle")}
            </p>
            <ul className="space-y-1">
              {receipts.slice(0, 5).map((item) => {
                const outcome = attentionReceiptOutcome(item);
                return (
                  <li
                    key={item.id}
                    className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2 py-1 text-[10px]"
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-medium text-ink-muted">
                        {t(paAttentionKindKey(item.kind))}
                      </span>
                      <span className={`font-medium ${RECEIPT_TONE[outcome]}`}>
                        {t(RECEIPT_OUTCOME_KEY[outcome])}
                      </span>
                      <span className="ml-auto text-ink-subtle">
                        {item.answered_at
                          ? new Date(item.answered_at).toLocaleString()
                          : ""}
                      </span>
                    </div>
                    <p className="mt-0.5 truncate text-ink">{item.human_action}</p>
                    {(item.project_name || item.task_title) && (
                      <p className="mt-0.5 truncate text-ink-subtle">
                        {[item.project_name, item.task_title]
                          .filter(Boolean)
                          .join(" · ")}
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </Panel>
      <PaWorkbenchView
        tasks={items}
        health={health.data}
        selected={detail.data ?? items.find((item) => item.id === activeId) ?? null}
        events={timeline.data?.events ?? detail.data?.events ?? []}
        busy={control.isPending || respond.isPending}
        onSelect={(id) => setSelectedId(id)}
        onControl={(id, action, meta) => control.mutate({ id, action, meta })}
        onRespond={(id, body) => respond.mutate({ id, body })}
      />
    </div>
  );
}
