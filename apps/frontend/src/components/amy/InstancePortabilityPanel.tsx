import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  personalAPI,
  type InstanceBundleSummary,
} from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";

/** 个人实例包：整包导出（JSON）、空实例恢复与非空实例合并（默认预检，确认后应用）。 */
export function InstancePortabilityPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [fileName, setFileName] = useState("");
  const [bundle, setBundle] = useState<Record<string, unknown> | null>(null);
  const [parseError, setParseError] = useState<string | null>(null);
  const [preview, setPreview] = useState<InstanceBundleSummary | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [mode, setMode] = useState<"restore" | "merge">("restore");

  const exportBundle = useMutation({
    mutationFn: personalAPI.exportInstanceBundle,
    onSuccess: (data) => {
      const blob = new Blob([JSON.stringify(data, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      const stamp = new Date().toISOString().slice(0, 10);
      anchor.href = url;
      anchor.download = `ametrine-instance-${stamp}.json`;
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(t("personal.instanceExported"), "success");
    },
    onError: (error: Error) =>
      toast(t("personal.instanceImportExportedFailed", { msg: error.message }), "error"),
  });

  const chooseFile = async (file: File | undefined) => {
    setPreview(null);
    setImportError(null);
    setParseError(null);
    setBundle(null);
    setFileName(file?.name || "");
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as unknown;
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error(t("personal.instanceImportInvalid"));
      }
      setBundle(parsed as Record<string, unknown>);
    } catch (error) {
      setParseError(
        error instanceof Error && error.message
          ? error.message
          : t("personal.instanceImportInvalid"),
      );
    }
  };

  const previewImport = useMutation({
    mutationFn: (vars: { data: Record<string, unknown>; mode: "restore" | "merge" }) =>
      personalAPI.importInstanceBundle(vars.data, {
        dryRun: true,
        confirm: false,
        mode: vars.mode,
      }),
    onSuccess: (summary) => {
      setPreview(summary);
      setImportError(null);
    },
    onError: (error: Error) => setImportError(error.message),
  });

  const applyImport = useMutation({
    mutationFn: (vars: { data: Record<string, unknown>; mode: "restore" | "merge" }) =>
      personalAPI.importInstanceBundle(vars.data, {
        dryRun: false,
        confirm: true,
        mode: vars.mode,
      }),
    onSuccess: (summary, vars) => {
      setPreview(summary);
      setImportError(null);
      const importedCount = summary.imported?.memory ?? summary.counts.memory;
      toast(
        t(
          vars.mode === "merge"
            ? "personal.instanceMergeApplied"
            : "personal.instanceImportSuccess",
          { memory: importedCount },
        ),
        "success",
      );
      queryClient.invalidateQueries({ queryKey: ["personal"] });
    },
    onError: (error: Error) => setImportError(error.message),
  });

  const actionLabel = (action: string | undefined) => {
    if (action === "import") return t("personal.instanceActionImport");
    if (action === "skip") return t("personal.instanceActionSkip");
    if (action === "fill_missing") return t("personal.instanceActionFill");
    return action || t("personal.instanceActionNone");
  };
  const listLabel = (items: string[] | undefined) =>
    items && items.length > 0 ? items.join(", ") : t("personal.instanceActionNone");

  const summary = preview;
  const canApply = Boolean(bundle && summary?.valid && summary?.applicable);

  return (
    <div className="space-y-4 px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="a-btn a-btn-outline !py-1 text-[11px]"
          disabled={exportBundle.isPending}
          onClick={() => exportBundle.mutate()}
        >
          {exportBundle.isPending
            ? t("personal.instanceExporting")
            : t("personal.instanceExport")}
        </button>
      </div>

      <div className="rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/40 p-3">
        <p className="text-[11px] font-medium text-ink-muted">
          {t("personal.instanceImportTitle")}
        </p>
        <p className="mt-0.5 text-[10px] leading-relaxed text-ink-subtle">
          {t("personal.instanceImportDesc")}
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <span className="text-[11px] text-ink-muted">
            {t("personal.instanceImportMode")}
          </span>
          {(["restore", "merge"] as const).map((value) => (
            <button
              key={value}
              type="button"
              className={
                mode === value
                  ? "a-btn a-btn-primary !py-1 text-[11px]"
                  : "a-btn a-btn-outline !py-1 text-[11px]"
              }
              onClick={() => {
                setMode(value);
                setPreview(null);
                setImportError(null);
              }}
            >
              {t(
                value === "merge"
                  ? "personal.instanceModeMerge"
                  : "personal.instanceModeRestore",
              )}
            </button>
          ))}
        </div>
        {mode === "merge" && (
          <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
            {t("personal.instanceModeMergeHint")}
          </p>
        )}
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            aria-label={t("personal.instanceImportChoose")}
            className="max-w-full text-[11px] text-ink-muted file:mr-2 file:rounded-full file:border file:border-line-subtle file:bg-surface file:px-2.5 file:py-1 file:text-[11px] file:text-ink-muted"
            onChange={(event) => void chooseFile(event.target.files?.[0])}
          />
          <button
            type="button"
            className="a-btn a-btn-ghost !py-1 text-[11px]"
            disabled={!bundle || previewImport.isPending}
            onClick={() => bundle && previewImport.mutate({ data: bundle, mode })}
          >
            {previewImport.isPending
              ? t("personal.instanceImportChecking")
              : t("personal.instanceImportPreview")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={!canApply || applyImport.isPending}
            onClick={() => bundle && applyImport.mutate({ data: bundle, mode })}
          >
            {applyImport.isPending
              ? t("personal.instanceImporting")
              : t("personal.instanceImportConfirm")}
          </button>
        </div>
        {fileName && bundle && !parseError && (
          <p className="mt-1.5 text-[10px] text-ink-subtle">
            {t("personal.instanceImportFileReady", { name: fileName })}
          </p>
        )}
        {parseError && (
          <p className="mt-1.5 break-words text-[11px] text-danger">{parseError}</p>
        )}
        {importError && (
          <p className="mt-1.5 break-words text-[11px] text-danger">
            {t("personal.instanceImportFailed", { msg: importError })}
          </p>
        )}
        {summary && (
          <div className="mt-2 space-y-1 text-[11px] text-ink-muted">
            <p>
              {t("personal.instanceImportPreviewResult", {
                state: t(
                  summary.applicable
                    ? "personal.instanceImportApplicable"
                    : "personal.instanceImportNotApplicable",
                ),
                ledger: summary.counts.ledger,
                memory: summary.counts.memory,
                charter_versions: summary.counts.charter_versions,
                companions: summary.counts.companions,
              })}
            </p>
            {summary.conflicts.length > 0 && (
              <p className="text-warning">
                {t("personal.instanceImportConflicts", {
                  conflicts: summary.conflicts.join(", "),
                })}
              </p>
            )}
            {summary.errors.length > 0 && (
              <p className="text-danger">
                {t("personal.instanceImportErrors", {
                  errors: summary.errors.slice(0, 5).join("; "),
                })}
              </p>
            )}
            {summary.merge_plan && (
              <div className="mt-2 space-y-0.5 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2 text-[10px] leading-relaxed text-ink-muted">
                <p className="font-medium text-ink-muted">
                  {t("personal.instanceMergePlanTitle")}
                </p>
                <p>
                  {t("personal.instanceMergeLedger", {
                    action: actionLabel(summary.merge_plan.ledger.action),
                    rows: summary.merge_plan.ledger.rows,
                  })}
                </p>
                <p>
                  {t("personal.instanceMergeMemory", {
                    candidates: summary.merge_plan.memory.candidates,
                    duplicates: summary.merge_plan.memory.duplicates,
                  })}
                </p>
                <p>
                  {t("personal.instanceMergeCharter", {
                    action: actionLabel(summary.merge_plan.charter.action),
                    versions: summary.merge_plan.charter.versions,
                  })}
                </p>
                <p>
                  {t("personal.instanceMergeCompanions", {
                    add: listLabel(summary.merge_plan.companions.add),
                    skip: listLabel(summary.merge_plan.companions.skip),
                  })}
                </p>
                <p>
                  {t("personal.instanceMergePreferences", {
                    fill: listLabel(summary.merge_plan.preferences.fill),
                    skip: listLabel(summary.merge_plan.preferences.skip),
                  })}
                </p>
                <p>{t("personal.instanceMergeSettings")}</p>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
