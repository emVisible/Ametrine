import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { kernelAPI, type KernelStatus } from "../api/kernel";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import { useToast } from "../hooks/useToast";
import { InfoIcon, WarningIcon } from "./icons";
import { Select } from "./ui";

const QUERY_KEY = ["kernel", "dsh"];

const PHASE_KEYS: Record<string, MsgKey> = {
  queued: "kernel.phaseQueued",
  checking: "kernel.phaseChecking",
  installing: "kernel.phaseInstalling",
  validating: "kernel.phaseValidating",
  switching: "kernel.phaseSwitching",
};

function formatTime(raw: string | null | undefined): string {
  if (!raw) return "";
  const date = new Date(raw);
  return Number.isNaN(date.getTime()) ? raw : date.toLocaleString();
}

export function KernelPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [selectedVersion, setSelectedVersion] = useState("");

  const {
    data: status,
    isLoading,
    isError,
    error,
    refetch,
  } = useQuery<KernelStatus>({
    queryKey: QUERY_KEY,
    queryFn: kernelAPI.status,
    refetchInterval: (query) => (query.state.data?.operation ? 1500 : false),
  });

  const applyStatus = (next: KernelStatus) => {
    queryClient.setQueryData(QUERY_KEY, next);
    queryClient.invalidateQueries({ queryKey: ["build", "status"] });
  };
  const fail = (e: Error) => toast(t("kernel.actionFailed", { msg: e.message }), "error");

  const check = useMutation({
    mutationFn: kernelAPI.check,
    onSuccess: applyStatus,
    onError: fail,
  });
  const update = useMutation({
    mutationFn: (version?: string) => kernelAPI.update(version),
    onSuccess: (next) => {
      applyStatus(next);
      if (next.operation) toast(t("kernel.updateStarted"), "info");
    },
    onError: fail,
  });
  const rollback = useMutation({
    mutationFn: (version?: string) => kernelAPI.rollback(version),
    onSuccess: (next) => {
      applyStatus(next);
      toast(t("kernel.rolledBack", { version: next.active_version }), "success");
    },
    onError: fail,
  });
  const settings = useMutation({
    mutationFn: (autoUpdate: boolean) => kernelAPI.setAutoUpdate(autoUpdate),
    onSuccess: (next) => {
      applyStatus(next);
      toast(
        next.auto_update ? t("kernel.autoUpdateOn") : t("kernel.autoUpdateOff"),
        "success",
      );
    },
    onError: fail,
  });

  if (isLoading || !status) {
    return (
      <section className="a-card px-4 py-10 text-center text-[--text-sm] text-ink-subtle">
        {isError ? (
          <span className="flex flex-wrap items-center justify-center gap-2 text-danger">
            <WarningIcon className="h-4 w-4" />
            {t("kernel.loadFailed", { msg: (error as Error)?.message ?? "" })}
            <button type="button" className="a-btn a-btn-outline !py-1" onClick={() => refetch()}>
              {t("kernel.retry")}
            </button>
          </span>
        ) : (
          t("common.loading")
        )}
      </section>
    );
  }

  const operation = status.operation;
  const busy = Boolean(operation);
  const pending = check.isPending || update.isPending || rollback.isPending || settings.isPending;
  const available = Array.from(
    new Set([
      ...(status.latest_version ? [status.latest_version] : []),
      ...status.installed.map((item) => item.version),
      ...status.available_versions,
    ]),
  );
  const targetVersion = selectedVersion || status.latest_version || available[0] || "";
  const lastUpdate = status.last_update;
  const phaseKey = operation ? (PHASE_KEYS[operation.phase] ?? "kernel.phaseQueued") : null;

  return (
    <section className="a-card divide-y divide-line-subtle px-4">
      <div className="py-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="text-[--text-sm] font-medium text-ink">{t("kernel.title")}</p>
            <p className="mt-0.5 text-[11px] text-ink-subtle">{t("kernel.desc")}</p>
          </div>
          <span
            className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${
              status.runtime_present
                ? "border-accent-border bg-accent-soft text-accent-ink"
                : "border-danger/40 bg-danger/10 text-danger"
            }`}
          >
            v{status.active_version}
            {status.runtime_present ? "" : ` · ${t("kernel.runtimeMissing")}`}
          </span>
        </div>
      </div>

      <dl className="grid gap-x-4 gap-y-2 py-3 text-[12px] sm:grid-cols-[7.5rem_minmax(0,1fr)]">
        <dt className="text-ink-subtle">{t("kernel.lockedVersion")}</dt>
        <dd className="font-mono text-ink">v{status.locked_version}</dd>
        <dt className="text-ink-subtle">{t("kernel.latestVersion")}</dt>
        <dd className="text-ink">
          {status.latest_version ? (
            <span className="inline-flex flex-wrap items-center gap-2">
              <span className="font-mono">v{status.latest_version}</span>
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] ${
                  status.update_available
                    ? "bg-accent-soft text-accent-ink"
                    : "bg-surface-sunken text-ink-subtle"
                }`}
              >
                {status.update_available
                  ? t("kernel.updateAvailable")
                  : t("kernel.upToDate")}
              </span>
            </span>
          ) : (
            <span className="text-ink-subtle">{t("kernel.notChecked")}</span>
          )}
          {status.last_checked_at && (
            <span className="ml-2 text-[11px] text-ink-subtle">
              {formatTime(status.last_checked_at)}
            </span>
          )}
        </dd>
        <dt className="text-ink-subtle">{t("kernel.installedVersions")}</dt>
        <dd className="flex flex-wrap gap-1.5">
          {status.installed.length === 0 ? (
            <span className="text-ink-subtle">—</span>
          ) : (
            status.installed.map((item) => (
              <span
                key={item.version}
                className={`rounded-full border px-2 py-0.5 font-mono text-[10px] ${
                  item.active
                    ? "border-accent-border bg-accent-soft text-accent-ink"
                    : "border-line bg-surface text-ink-muted"
                }`}
              >
                v{item.version}
                {item.active ? ` · ${t("kernel.activeTag")}` : ""}
              </span>
            ))
          )}
        </dd>
        <dt className="text-ink-subtle">{t("kernel.runtimePath")}</dt>
        <dd className="truncate font-mono text-[11px] text-ink-subtle" title={status.runtime_bin}>
          {status.runtime_dir}
        </dd>
      </dl>

      {status.last_check_error && (
        <p className="flex items-start gap-2 py-2 text-[11px] leading-relaxed text-danger">
          <WarningIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>{t("kernel.checkError", { msg: status.last_check_error })}</span>
        </p>
      )}

      {operation && phaseKey && (
        <p className="flex items-start gap-2 py-2 text-[11px] leading-relaxed text-accent-ink">
          <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>{t("kernel.operationLine", { phase: t(phaseKey), version: operation.version })}</span>
        </p>
      )}

      {lastUpdate && (
        <p
          className={`flex items-start gap-2 py-2 text-[11px] leading-relaxed ${
            lastUpdate.status === "failed" ? "text-danger" : "text-ink-subtle"
          }`}
        >
          {lastUpdate.status === "failed" ? (
            <WarningIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : (
            <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          )}
          <span>
            {lastUpdate.status === "failed"
              ? t("kernel.lastUpdateFailed", {
                  version: lastUpdate.version,
                  msg: lastUpdate.error ?? "",
                })
              : t("kernel.lastUpdateOk", {
                  version: lastUpdate.version,
                  time: formatTime(lastUpdate.at),
                })}
          </span>
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2 py-3">
        <button
          type="button"
          className="a-btn a-btn-outline !py-1"
          disabled={busy || pending}
          onClick={() => check.mutate()}
        >
          {check.isPending ? t("kernel.checking") : t("kernel.check")}
        </button>
        {status.update_available && status.latest_version && (
          <button
            type="button"
            className="a-btn a-btn-primary !py-1"
            disabled={busy || pending}
            onClick={() => update.mutate(status.latest_version ?? undefined)}
          >
            {t("kernel.updateLatest", { version: status.latest_version })}
          </button>
        )}
        {status.previous_version && (
          <button
            type="button"
            className="a-btn a-btn-outline !py-1"
            disabled={busy || pending || !status.installed.some((item) => item.version === status.previous_version)}
            onClick={() => rollback.mutate(status.previous_version ?? undefined)}
          >
            {t("kernel.rollback", { version: status.previous_version })}
          </button>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2 py-3">
        <span className="text-[11px] text-ink-subtle">{t("kernel.manualVersion")}</span>
        <Select
          aria-label={t("kernel.manualVersion")}
          value={targetVersion}
          disabled={busy || pending || available.length === 0}
          onChange={(value) => setSelectedVersion(String(value))}
          className="!w-40"
          options={available.map((version) => ({
            value: version,
            label:
              version === status.active_version
                ? `v${version} · ${t("kernel.activeTag")}`
                : `v${version}`,
          }))}
        />
        <button
          type="button"
          className="a-btn a-btn-outline !py-1"
          disabled={busy || pending || !targetVersion || targetVersion === status.active_version}
          onClick={() => update.mutate(targetVersion)}
        >
          {t("kernel.updateSelected")}
        </button>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 py-3">
        <div className="min-w-0">
          <p className="text-[--text-sm] font-medium text-ink">{t("kernel.autoUpdate")}</p>
          <p className="mt-0.5 text-[11px] text-ink-subtle">{t("kernel.autoUpdateDesc")}</p>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={status.auto_update}
          disabled={busy || pending}
          onClick={() => settings.mutate(!status.auto_update)}
          className={`a-btn !py-1 ${status.auto_update ? "a-btn-primary" : "a-btn-outline"}`}
        >
          {status.auto_update ? t("settings.on") : t("settings.off")}
        </button>
      </div>
    </section>
  );
}
