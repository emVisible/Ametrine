import { useMemo } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { personalAPI } from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import { Panel, StatusBadge } from "../ui";
import { CompanionManager } from "./CompanionManager";
import { LegacyMemoryLedger } from "./LegacyMemoryLedger";
import { MemoryDataPanel } from "./MemoryDataPanel";

export function MemorySystemSection({
  onOpenEvent,
}: {
  onOpenEvent: (id: string) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();

  const healthQuery = useQuery({
    queryKey: ["personal", "memory-home", "health"],
    queryFn: () => personalAPI.memoryHealth(),
  });
  const health = healthQuery.data;

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["personal", "memory-home"] });
    queryClient.invalidateQueries({ queryKey: ["personal", "memory"] });
  };
  const maintain = useMutation({
    mutationFn: () => personalAPI.maintainMemory(),
    onSuccess: () => {
      toast(t("memoryHome.maintainQueued"), "success");
      invalidate();
    },
    onError: (error: Error) =>
      toast(t("memoryHome.actionFailed", { msg: error.message }), "error"),
  });
  const rollback = useMutation({
    mutationFn: (jobId: string) => personalAPI.rollbackMaintenance(jobId),
    onSuccess: (result) => {
      const skipped = Array.isArray(result.skipped) ? result.skipped.length : 0;
      const base = t("memoryHome.rollbackDone", { n: result.rolled_back });
      toast(
        skipped ? `${base} ${t("memoryHome.rollbackSkipped", { n: skipped })}` : base,
        "success",
      );
      invalidate();
    },
    onError: (error: Error) =>
      toast(t("memoryHome.actionFailed", { msg: error.message }), "error"),
  });

  const lastJob = (health?.last_job ?? null) as {
    id?: string;
    job_type?: string;
    status?: string;
    summary?: Record<string, unknown>;
  } | null;
  const lastSummary =
    lastJob?.summary && typeof lastJob.summary === "object"
      ? (lastJob.summary as Record<string, unknown>)
      : {};
  const canRollback = Boolean(
    lastJob?.id &&
      lastJob.status === "done" &&
      lastSummary.rollback_available === true,
  );
  const lastStats = ["auto_accepted", "merged", "archived", "expired"].some(
    (key) => Number(lastSummary[key] || 0) > 0,
  );
  const healthLabel = useMemo(() => {
    if (!health) return "";
    if (health.status === "empty") return t("memoryHome.statusEmpty");
    if (health.status === "error") return t("memoryHome.statusError");
    if (health.status === "attention") return t("memoryHome.statusAttention");
    return t("memoryHome.statusOk");
  }, [health, t]);

  return (
    <div className="space-y-4">
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,0.85fr)]">
        <CompanionManager />

        <Panel title={t("memoryHome.healthTitle")} description={t("memoryHome.healthDesc")}>
          <div className="space-y-2 px-4 py-3 text-[11px] text-ink-subtle">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge
                tone={
                  health?.status === "error"
                    ? "danger"
                    : health?.status === "attention"
                      ? "warning"
                      : "success"
                }
                dot
              >
                {healthLabel}
              </StatusBadge>
              {health && (
                <span>{t("memoryHome.memoryCount", { n: health.total })}</span>
              )}
            </div>
            {lastJob && (
              <p>
                {t("memoryHome.lastJob", {
                  type: String(lastJob.job_type || ""),
                  status: String(lastJob.status || ""),
                })}
              </p>
            )}
            {lastJob && lastStats && (
              <p>
                {t("memoryHome.lastJobStats", {
                  accepted: Number(lastSummary.auto_accepted || 0),
                  merged: Number(lastSummary.merged || 0),
                  archived: Number(lastSummary.archived || 0),
                  expired: Number(lastSummary.expired || 0),
                })}
              </p>
            )}
            {health?.llm && (
              <p>
                {health.llm.enabled
                  ? t("memoryHome.llmUsage", {
                      used: health.llm.used_today,
                      limit: health.llm.daily_limit,
                      day: health.llm.day,
                    })
                  : t("memoryHome.llmDisabled")}
              </p>
            )}
            <div className="flex flex-wrap items-center gap-2 border-t border-line-subtle pt-2">
              {canRollback && lastJob?.id && (
                <button
                  type="button"
                  className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                  disabled={rollback.isPending}
                  onClick={() => rollback.mutate(lastJob.id as string)}
                >
                  {rollback.isPending
                    ? t("memoryHome.rollingBack")
                    : t("memoryHome.rollbackLast")}
                </button>
              )}
              <button
                type="button"
                className="a-btn a-btn-outline !px-2.5 !py-0.5 text-[11px]"
                disabled={maintain.isPending}
                onClick={() => maintain.mutate()}
              >
                {maintain.isPending
                  ? t("memoryHome.maintaining")
                  : t("memoryHome.maintain")}
              </button>
              <Link
                to="/settings"
                className="ml-auto text-[11px] text-accent-ink hover:underline"
              >
                {t("memoryHome.preferencesLink")}
              </Link>
            </div>
          </div>
        </Panel>
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-2">
        <MemoryDataPanel
          onRollback={(jobId) => rollback.mutate(jobId)}
          rollbackPending={rollback.isPending}
        />
      </div>

      <LegacyMemoryLedger onOpenEvent={onOpenEvent} />
    </div>
  );
}
