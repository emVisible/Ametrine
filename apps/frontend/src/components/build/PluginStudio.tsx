import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { pluginAPI } from "../../api/build";
import {
  EmptyState,
  ErrorState,
  Loading,
  PageHeader,
  Panel,
  StatusBadge,
} from "../ui";
import { useConfirm } from "../../hooks/useConfirm";
import { confirmPluginAction } from "./pluginConfirm";
import { useIsAdmin } from "../../hooks/useAuth";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";

function localized(value: unknown): string {
  if (typeof value === "string") return value;
  if (value && typeof value === "object") {
    const obj = value as Record<string, unknown>;
    for (const key of ["zh-CN", "zh", "en", "en-US"]) {
      if (typeof obj[key] === "string") return String(obj[key]);
    }
    const first = Object.values(obj).find((item) => typeof item === "string");
    if (typeof first === "string") return first;
  }
  return "";
}

function renderResult(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2).slice(0, 4000);
  } catch {
    return String(value);
  }
}

export default function PluginStudio() {
  const { t } = useI18n();
  const isAdmin = useIsAdmin();
  const confirm = useConfirm();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [profile, setProfile] = useState<"active" | "dev">("active");
  const [installSpec, setInstallSpec] = useState("");
  const [label, setLabel] = useState("");
  const [lastResult, setLastResult] = useState<unknown>(null);
  const [indexesText, setIndexesText] = useState<string | null>(null);
  const [marketText, setMarketText] = useState("");
  const [marketUrl, setMarketUrl] = useState("");
  const [marketResult, setMarketResult] = useState<Record<string, unknown> | null>(null);
  const [searching, setSearching] = useState(false);

  const overview = useQuery({
    queryKey: ["build", "plugins"],
    queryFn: pluginAPI.overview,
    enabled: isAdmin,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["build", "plugins"] });
    queryClient.invalidateQueries({ queryKey: ["build", "status"] });
  };

  const handleResult = (value: unknown) => {
    const envelope = value as { result?: unknown } | null;
    const result = envelope?.result ?? value;
    setLastResult(result);
    invalidate();
    const application = (result as Record<string, unknown> | null)?.application;
    if (application === "failed") {
      toast(t("build.pluginUnavailable"), "error");
    } else {
      toast(t("build.installDone"), "success");
    }
  };

  const install = useMutation({
    mutationFn: (spec: string) =>
      pluginAPI.install({
        profile,
        spec,
        enabled: true,
        confirm: true,
      }),
    onSuccess: (value) => {
      setInstallSpec("");
      handleResult(value);
    },
    onError: (error) => toast((error as Error).message, "error"),
  });

  const requestInstall = (spec: string) => {
    const trimmed = spec.trim();
    if (!trimmed) return;
    void confirmPluginAction(
      confirm,
      {
        title: t("build.installConfirmTitle"),
        confirmLabel: t("build.install"),
        tone: "danger",
        message: (
          <div className="space-y-1.5 text-[11px]">
            <div>{t("build.installConfirmProfile", { profile })}</div>
            <div className="break-all font-mono text-[10px]">
              {t("build.installConfirmSource", { spec: trimmed })}
            </div>
            <ul className="list-disc space-y-1 pl-4">
              <li>{t("build.installRiskEffective")}</li>
              <li>{t("build.installRiskSnapshot")}</li>
            </ul>
          </div>
        ),
      },
      () => install.mutate(trimmed),
    );
  };

  const snapshot = useMutation({
    mutationFn: () => pluginAPI.snapshot(profile, label.trim() || "manual"),
    onSuccess: () => {
      setLabel("");
      invalidate();
      toast(t("build.snapshot"), "success");
    },
    onError: (error) => toast((error as Error).message, "error"),
  });

  const rollback = useMutation({
    mutationFn: (id: string) => pluginAPI.rollback(id, true),
    onSuccess: (value) => {
      handleResult(value);
    },
    onError: (error) => toast((error as Error).message, "error"),
  });

  const setBundle = useMutation({
    mutationFn: ({ name, enabled }: { name: string; enabled: boolean }) =>
      pluginAPI.setBundleEnabled(profile, name, enabled, true),
    onSuccess: handleResult,
    onError: (error) => toast((error as Error).message, "error"),
  });

  const removeBundle = useMutation({
    mutationFn: (name: string) => pluginAPI.remove(profile, name, true),
    onSuccess: handleResult,
    onError: (error) => toast((error as Error).message, "error"),
  });

  const effectiveIndexes = indexesText ?? (overview.data?.market_indexes ?? []).join("\n");
  const effectiveMarketUrl = marketUrl || overview.data?.market_indexes?.[0] || "";

  const saveIndexes = useMutation({
    mutationFn: () =>
      pluginAPI.setIndexes(
        effectiveIndexes.split("\n").map((line) => line.trim()).filter(Boolean),
        true,
      ),
    onSuccess: (data) => {
      setIndexesText(data.indexes.join("\n"));
      setMarketUrl((prev) => (data.indexes.includes(prev) ? prev : data.indexes[0] || ""));
      invalidate();
      toast(t("build.saveIndexes"), "success");
    },
    onError: (error) => toast((error as Error).message, "error"),
  });

  const runSearch = async (text: string) => {
    if (!effectiveMarketUrl) return;
    setSearching(true);
    try {
      const data = await pluginAPI.market(effectiveMarketUrl, text, 0, 20);
      setMarketResult((data.result as Record<string, unknown> | null) ?? null);
    } catch (error) {
      toast((error as Error).message, "error");
    } finally {
      setSearching(false);
    }
  };

  const bundles = overview.data?.bundles ?? [];
  const snapshots = overview.data?.snapshots ?? [];
  const rows = useMemo(
    () => (overview.data?.plugins ?? []).filter((row) => row.entryId || row.id).slice(0, 80),
    [overview.data],
  );
  const entries = Array.isArray(marketResult?.entries) ? (marketResult.entries as Record<string, unknown>[]) : [];

  if (!isAdmin) {
    return (
      <div className="mx-auto w-full max-w-[72rem] px-4 py-6 md:px-8">
        <PageHeader title={t("build.pluginStudio")} description={t("build.pluginDesc")} />
        <EmptyState title={t("build.pluginUnavailable")} description={t("forbidden.desc")} />
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-[80rem] px-4 py-6 md:px-8">
      <PageHeader
        title={t("build.pluginStudio")}
        description={t("build.pluginDesc")}
        actions={
          <div className="flex items-center gap-2">
            <Link to="/build" className="a-btn a-btn-ghost">
              {t("build.backToBuild")}
            </Link>
            <div className="flex rounded-[--radius-sm] border border-line-subtle p-0.5">
              {(["active", "dev"] as const).map((key) => (
                <button
                  key={key}
                  type="button"
                  className={`a-btn !px-2 !py-1 text-[11px] ${profile === key ? "a-btn-primary" : "a-btn-ghost"}`}
                  onClick={() => setProfile(key)}
                >
                  {t(key === "active" ? "build.activeProfile" : "build.devProfile")}
                </button>
              ))}
            </div>
          </div>
        }
      />

      {overview.isLoading ? (
        <Loading />
      ) : overview.isError ? (
        <ErrorState error={overview.error} onRetry={() => overview.refetch()} />
      ) : overview.data && !overview.data.ready ? (
        <EmptyState
          title={t("build.pluginUnavailable")}
          description={overview.data.error || "profile 尚未初始化"}
        />
      ) : (
        <div className="space-y-4">
          <Panel
            title={t("build.install")}
            description={profile === "active" ? "ametrine-build" : "ametrine-build-dev"}
            actions={
              <StatusBadge tone="success" dot>
                {String((overview.data?.profiles as Record<string, unknown> | undefined)?.version ?? "")}
              </StatusBadge>
            }
          >
            <div className="space-y-2 px-4 py-3">
              <div className="flex flex-wrap gap-2">
                <input
                  className="a-input min-w-56 flex-1"
                  value={installSpec}
                  onChange={(event) => setInstallSpec(event.target.value)}
                  placeholder={t("build.installPlaceholder")}
                />
                <button
                  type="button"
                  className="a-btn a-btn-primary"
                  disabled={!installSpec.trim() || install.isPending}
                  onClick={() => requestInstall(installSpec)}
                >
                  {install.isPending ? "…" : t("build.install")}
                </button>
              </div>
              {lastResult !== null && (
                <details className="rounded-[--radius-sm] bg-surface-sunken px-2.5 py-1.5">
                  <summary className="cursor-pointer text-[11px] text-ink-muted">{t("build.installDone")}</summary>
                  <pre className="mt-1 max-h-64 overflow-auto whitespace-pre-wrap break-all font-mono text-[10px] text-ink-subtle">
                    {renderResult(lastResult)}
                  </pre>
                </details>
              )}
            </div>
          </Panel>

          <Panel title={t("build.bundles")} bodyClass="max-h-[26rem] overflow-y-auto">
            {bundles.length === 0 ? (
              <p className="px-4 py-4 text-[11px] text-ink-subtle">{t("build.noBundles")}</p>
            ) : (
              <table className="w-full text-left text-[11px]">
                <thead className="sticky top-0 bg-surface-sunken text-ink-subtle">
                  <tr>
                    <th className="px-3 py-1.5 font-medium">name</th>
                    <th className="px-2 py-1.5 font-medium">version</th>
                    <th className="px-2 py-1.5 font-medium">state</th>
                    <th className="px-2 py-1.5 font-medium">actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle">
                  {bundles.map((bundle) => {
                    const name = String(bundle.name ?? "");
                    const builtin = name.startsWith("@deepseek-ai/");
                    return (
                      <tr key={name} className="align-top">
                        <td className="px-3 py-1.5">
                          <div className="font-mono text-[10px] text-ink">{name}</div>
                          {Boolean(bundle.description) && (
                            <div className="mt-0.5 line-clamp-2 text-[10px] text-ink-subtle">{String(bundle.description)}</div>
                          )}
                          {Boolean(bundle.error) && (
                            <div className="mt-0.5 text-[10px] text-danger">{renderResult(bundle.error)}</div>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-ink-muted">{String(bundle.version ?? "—")}</td>
                        <td className="px-2 py-1.5">
                          <StatusBadge tone={bundle.enabled ? "success" : "neutral"}>
                            {bundle.enabled ? "enabled" : "disabled"}
                          </StatusBadge>
                          <div className="mt-0.5 text-[10px] text-ink-subtle">
                            {Number(bundle.rows ?? 0)} rows / {Number(bundle.overrides ?? 0)} overrides
                          </div>
                        </td>
                        <td className="px-2 py-1.5">
                          <div className="flex flex-wrap gap-1">
                            {!builtin && (
                              <button
                                type="button"
                                className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                                disabled={setBundle.isPending}
                                onClick={async () => {
                                  if (!bundle.removable && bundle.enabled) return;
                                  const ok = await confirm({
                                    title: t("build.enableConfirmTitle"),
                                    message: t("build.enableConfirmMessage", {
                                      profile,
                                      name,
                                      state: !bundle.enabled
                                        ? t("build.enable")
                                        : t("build.disable"),
                                    }),
                                    tone: "danger",
                                  });
                                  if (ok) setBundle.mutate({ name, enabled: !bundle.enabled });
                                }}
                              >
                                {bundle.enabled ? t("build.disable") : t("build.enable")}
                              </button>
                            )}
                            {!builtin && Boolean(bundle.removable) && (
                              <button
                                type="button"
                                className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px] text-danger"
                                disabled={removeBundle.isPending}
                                onClick={async () => {
                                  const ok = await confirm({
                                    title: `${t("build.remove")} ${name}`,
                                    message: name,
                                    tone: "danger",
                                  });
                                  if (ok) removeBundle.mutate(name);
                                }}
                              >
                                {t("build.remove")}
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </Panel>

          <div className="grid gap-4 lg:grid-cols-2">
            <Panel
              title={t("build.snapshots")}
              description={profile === "active" ? "ametrine-build" : "ametrine-build-dev"}
            >
              <div className="space-y-2 px-4 py-3">
                <div className="flex gap-2">
                  <input
                    className="a-input min-w-0 flex-1"
                    value={label}
                    onChange={(event) => setLabel(event.target.value)}
                    placeholder="label"
                  />
                  <button
                    type="button"
                    className="a-btn a-btn-ghost"
                    disabled={snapshot.isPending}
                    onClick={() => snapshot.mutate()}
                  >
                    {t("build.snapshot")}
                  </button>
                </div>
                {snapshots.length === 0 ? (
                  <p className="text-[11px] text-ink-subtle">{t("build.noSnapshots")}</p>
                ) : (
                  <ul className="max-h-56 divide-y divide-line-subtle overflow-y-auto">
                    {snapshots.map((item) => (
                      <li key={item.id} className="flex items-center gap-2 py-1.5 text-[11px]">
                        <span className="min-w-0 flex-1 truncate">
                          {item.profile} · {item.label || item.id.slice(0, 8)}
                          <span className="ml-1 text-[10px] text-ink-subtle">
                            {item.created_at ? new Date(item.created_at).toLocaleString() : ""}
                          </span>
                        </span>
                        <button
                          type="button"
                          className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                          disabled={rollback.isPending}
                          onClick={async () => {
                            const ok = await confirm({
                              title: t("build.rollback"),
                              message: item.label || item.id,
                              tone: "danger",
                            });
                            if (ok) rollback.mutate(item.id);
                          }}
                        >
                          {t("build.rollback")}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </Panel>

            <Panel title={t("build.plugins")} bodyClass="max-h-72 overflow-y-auto">
              <ul className="divide-y divide-line-subtle">
                {rows.map((row) => (
                  <li key={String(row.entryId ?? row.id)} className="flex items-center gap-2 px-3 py-1.5 text-[11px]">
                    <span className="min-w-0 flex-1 truncate font-mono text-[10px]">
                      {String(row.id ?? row.entryId)}
                    </span>
                    <StatusBadge tone={row.enabled ? "success" : "neutral"}>
                      {row.enabled ? "on" : "off"}
                    </StatusBadge>
                  </li>
                ))}
              </ul>
            </Panel>
          </div>

          <Panel title={t("build.market")}>
            <div className="space-y-3 px-4 py-3">
              <label className="block text-[11px] text-ink-subtle">
                {t("build.indexes")}
                <textarea
                  className="a-input mt-1 min-h-20 w-full font-mono text-[11px]"
                  value={effectiveIndexes}
                  onChange={(event) => setIndexesText(event.target.value)}
                />
              </label>
              <div className="flex justify-end">
                <button
                  type="button"
                  className="a-btn a-btn-ghost"
                  disabled={saveIndexes.isPending}
                  onClick={async () => {
                    const count = effectiveIndexes
                      .split("\n")
                      .map((line) => line.trim())
                      .filter(Boolean).length;
                    const ok = await confirm({
                      title: t("build.indexesConfirmTitle"),
                      message: t("build.indexesConfirmMessage", { n: count }),
                      tone: "danger",
                    });
                    if (ok) saveIndexes.mutate();
                  }}
                >
                  {t("build.saveIndexes")}
                </button>
              </div>
              <div className="flex flex-wrap gap-2">
                <input
                  className="a-input min-w-48 flex-1 font-mono text-[11px]"
                  value={effectiveMarketUrl}
                  onChange={(event) => setMarketUrl(event.target.value)}
                  placeholder="index url"
                />
                <input
                  className="a-input min-w-40 flex-1"
                  value={marketText}
                  onChange={(event) => setMarketText(event.target.value)}
                  placeholder={t("build.search")}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") void runSearch(marketText);
                  }}
                />
                <button
                  type="button"
                  className="a-btn a-btn-primary"
                  disabled={searching || !effectiveMarketUrl}
                  onClick={() => void runSearch(marketText)}
                >
                  {t("build.search")}
                </button>
              </div>
              {entries.length > 0 && (
                <ul className="divide-y divide-line-subtle rounded-[--radius-sm] border border-line-subtle">
                  {entries.map((entry) => {
                    const versions = Array.isArray(entry.versions)
                      ? (entry.versions as Record<string, unknown>[])
                      : [];
                    const selected =
                      versions.find((version) => version.version === entry.defaultVersion) ??
                      versions[0];
                    const installTarget = selected?.install as Record<string, unknown> | undefined;
                    const spec = installTarget?.spec ? String(installTarget.spec) : "";
                    return (
                      <li key={String(entry.name)} className="flex items-start gap-2 px-3 py-2 text-[11px]">
                        <div className="min-w-0 flex-1">
                          <div className="font-medium text-ink">
                            {String(localized(entry.title) || entry.name)}
                          </div>
                          <div className="text-[10px] text-ink-subtle">{String(entry.name)}</div>
                          {Boolean(entry.description) && (
                            <p className="mt-0.5 text-[10px] text-ink-muted">{String(localized(entry.description))}</p>
                          )}
                        </div>
                        <button
                          type="button"
                          className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                          disabled={!spec || install.isPending}
                          onClick={() => requestInstall(spec)}
                        >
                          {t("build.install")}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </Panel>
        </div>
      )}
    </div>
  );
}
