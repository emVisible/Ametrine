import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { personalAPI, type MemoryImportSummary, type MemoryJob } from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import { ErrorState, Loading, Panel, StatusBadge } from "../ui";

const JOB_TYPE_KEYS: Record<string, MsgKey> = {
  turn_extract: "memoryHome.jobTypeTurnExtract",
  task_reflect: "memoryHome.jobTypeTaskReflect",
  daily_maintain: "memoryHome.jobTypeDailyMaintain",
  manual_maintain: "memoryHome.jobTypeManualMaintain",
};

function jobTone(status: string) {
  if (status === "done") return "success";
  if (status === "failed") return "danger";
  if (status === "running") return "accent";
  return "neutral";
}

function jobSummaryCounts(job: MemoryJob) {
  const summary =
    job.result_summary && typeof job.result_summary === "object" ? job.result_summary : {};
  const num = (key: string) => Number(summary[key] || 0);
  return {
    accepted: num("auto_accepted"),
    merged: num("merged"),
    archived: num("archived"),
    expired: num("expired"),
    changeCount: num("change_count"),
    rollbackAvailable: summary.rollback_available === true && !summary.rolled_back_at,
    rolledBack: typeof summary.rolled_back_at === "string" && summary.rolled_back_at !== "",
  };
}

function summaryStats(
  counts: ReturnType<typeof jobSummaryCounts>,
): boolean {
  return counts.accepted + counts.merged + counts.archived + counts.expired > 0;
}

export function MemoryDataPanel({
  onRollback,
  rollbackPending,
}: {
  onRollback: (jobId: string) => void;
  rollbackPending: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [importData, setImportData] = useState<Record<string, unknown> | null>(null);
  const [importPreview, setImportPreview] = useState<MemoryImportSummary | null>(null);
  const [importError, setImportError] = useState<string | null>(null);

  const jobs = useQuery({
    queryKey: ["personal", "memory-home", "jobs"],
    queryFn: () => personalAPI.memoryJobs(15),
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["personal", "memory-home"] });
    queryClient.invalidateQueries({ queryKey: ["personal", "memory"] });
  };

  const exportData = useMutation({
    mutationFn: () => personalAPI.exportMemory(),
    onSuccess: (data) => {
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      const stamp = new Date().toISOString().slice(0, 10);
      anchor.href = url;
      anchor.download = `ametrine-memory-${stamp}.json`;
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(t("memoryHome.exported"), "success");
    },
    onError: (error: Error) =>
      toast(t("memoryHome.actionFailed", { msg: error.message }), "error"),
  });

  const parseImportFile = async (file: File | undefined) => {
    setImportPreview(null);
    setImportError(null);
    setImportData(null);
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as unknown;
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error(t("memoryHome.importInvalid"));
      }
      setImportData(parsed as Record<string, unknown>);
    } catch (error) {
      setImportError(
        error instanceof Error && error.message ? error.message : t("memoryHome.importInvalid"),
      );
    }
  };

  const previewImport = useMutation({
    mutationFn: (data: Record<string, unknown>) => personalAPI.importMemory(data, true),
    onSuccess: (summary) => {
      setImportPreview(summary);
      setImportError(null);
    },
    onError: (error: Error) => setImportError(error.message),
  });

  const runImport = useMutation({
    mutationFn: (data: Record<string, unknown>) => personalAPI.importMemory(data, false),
    onSuccess: (summary) => {
      setImportPreview(summary);
      toast(
        t("memoryHome.imported", {
          imported: summary.imported,
          rejected: summary.rejected,
        }),
        "success",
      );
      invalidate();
    },
    onError: (error: Error) => setImportError(error.message),
  });

  const rebuild = useMutation({
    mutationFn: () => personalAPI.rebuildMemory(),
    onSuccess: (result) => {
      toast(t("memoryHome.rebuilt", { items: result.items, traces: result.traces }), "success");
      invalidate();
    },
    onError: (error: Error) =>
      toast(t("memoryHome.actionFailed", { msg: error.message }), "error"),
  });

  const jobItems = jobs.data?.items ?? [];
  const summary = importPreview;

  return (
    <>
      <Panel title={t("memoryHome.jobsTitle")} description={t("memoryHome.jobsDesc")}>
        {jobs.isLoading ? (
          <Loading />
        ) : jobs.isError ? (
          <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} />
        ) : jobItems.length ? (
          <ul className="space-y-2 px-4 py-3">
            {jobItems.map((job) => {
              const counts = jobSummaryCounts(job);
              const jobKey = JOB_TYPE_KEYS[job.job_type];
              return (
                <li
                  key={job.id}
                  className="rounded-[--radius-lg] border border-line-subtle bg-surface px-3 py-2"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusBadge tone={jobTone(job.status)} dot>
                      {job.status}
                    </StatusBadge>
                    <span className="text-[11px] font-medium text-ink">
                      {jobKey ? t(jobKey) : job.job_type}
                    </span>
                    <span className="ml-auto font-mono text-[10px] text-ink-subtle tnum">
                      {String(job.created_at || "").slice(0, 16).replace("T", " ")}
                    </span>
                  </div>
                  {summaryStats(counts) && (
                    <p className="mt-1 text-[10px] text-ink-subtle">
                      {t("memoryHome.lastJobStats", {
                        accepted: counts.accepted,
                        merged: counts.merged,
                        archived: counts.archived,
                        expired: counts.expired,
                      })}
                    </p>
                  )}
                  {job.last_error && (
                    <p className="mt-1 break-words text-[10px] text-danger">{job.last_error}</p>
                  )}
                  {counts.rolledBack && (
                    <p className="mt-1 text-[10px] text-ink-subtle">
                      {t("memoryHome.jobRolledBack")}
                    </p>
                  )}
                  {counts.rollbackAvailable && (
                    <div className="mt-1.5">
                      <button
                        type="button"
                        className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                        disabled={rollbackPending}
                        onClick={() => onRollback(job.id)}
                      >
                        {t("memoryHome.rollbackJob")}
                      </button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="px-4 py-3 text-[11px] text-ink-subtle">{t("memoryHome.jobsEmpty")}</p>
        )}
      </Panel>

      <Panel title={t("memoryHome.dataTitle")} description={t("memoryHome.dataDesc")}>
        <div className="space-y-4 px-4 py-3">
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              disabled={exportData.isPending}
              onClick={() => exportData.mutate()}
            >
              {exportData.isPending ? t("memoryHome.exporting") : t("memoryHome.export")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              disabled={rebuild.isPending}
              onClick={() => {
                if (window.confirm(t("memoryHome.rebuildConfirm"))) rebuild.mutate();
              }}
            >
              {rebuild.isPending ? t("memoryHome.rebuilding") : t("memoryHome.rebuild")}
            </button>
          </div>

          <div className="rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/40 p-3">
            <p className="text-[11px] font-medium text-ink-muted">{t("memoryHome.importTitle")}</p>
            <p className="mt-0.5 text-[10px] leading-relaxed text-ink-subtle">
              {t("memoryHome.importDesc")}
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <input
                ref={fileInputRef}
                type="file"
                accept="application/json,.json"
                aria-label={t("memoryHome.importChoose")}
                className="max-w-full text-[11px] text-ink-muted file:mr-2 file:rounded-full file:border file:border-line-subtle file:bg-surface file:px-2.5 file:py-1 file:text-[11px] file:text-ink-muted"
                onChange={(event) => void parseImportFile(event.target.files?.[0])}
              />
              <button
                type="button"
                className="a-btn a-btn-ghost !py-1 text-[11px]"
                disabled={!importData || previewImport.isPending}
                onClick={() => importData && previewImport.mutate(importData)}
              >
                {previewImport.isPending
                  ? t("memoryHome.importChecking")
                  : t("memoryHome.importPreview")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={!importData || !importPreview || runImport.isPending}
                onClick={() => importData && runImport.mutate(importData)}
              >
                {runImport.isPending
                  ? t("memoryHome.importing")
                  : t("memoryHome.importConfirm")}
              </button>
            </div>
            {importData && !importError && (
              <p className="mt-1.5 text-[10px] text-ink-subtle">
                {t("memoryHome.importFileReady")}
              </p>
            )}
            {importError && (
              <p className="mt-1.5 break-words text-[11px] text-danger">
                {t("memoryHome.importFailed", { msg: importError })}
              </p>
            )}
            {summary && (
              <div className="mt-2 space-y-1 text-[11px] text-ink-muted">
                <p>
                  {summary.dry_run
                    ? t("memoryHome.importPreviewResult", {
                        valid: summary.valid,
                        rejected: summary.rejected,
                      })
                    : t("memoryHome.importResult", {
                        imported: summary.imported,
                        rejected: summary.rejected,
                      })}
                </p>
                {summary.errors.length > 0 && (
                  <details className="text-[10px] text-ink-subtle">
                    <summary className="cursor-pointer select-none">
                      {t("memoryHome.importErrors", { n: summary.errors.length })}
                    </summary>
                    <ul className="mt-1 space-y-0.5">
                      {summary.errors.slice(0, 10).map((entry, index) => (
                        <li key={index} className="break-words">
                          {entry}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </div>
            )}
          </div>
        </div>
      </Panel>
    </>
  );
}
