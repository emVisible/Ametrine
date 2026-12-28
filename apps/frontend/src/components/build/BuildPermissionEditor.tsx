import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { buildAPI } from "../../api/build";
import { useConfirm } from "../../hooks/useConfirm";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import { ErrorNotice } from "../chat";
import { StatusBadge } from "../ui";
import {
  applyPresetToForm,
  parseLineList,
  presetFromForm,
  toNetworkMode,
  type CapabilityForm,
  type PermissionPreset,
} from "../../utils/buildProjects";

const PRESETS: { key: PermissionPreset; labelKey: MsgKey; descKey: MsgKey }[] = [
  { key: "offline", labelKey: "build.presetOffline", descKey: "build.presetOfflineDesc" },
  { key: "standard", labelKey: "build.presetStandard", descKey: "build.presetStandardDesc" },
  { key: "full", labelKey: "build.presetFull", descKey: "build.presetFullDesc" },
  { key: "custom", labelKey: "build.presetCustom", descKey: "build.presetCustomDesc" },
];

export function BuildPermissionEditor({
  value,
  onChange,
  disabled = false,
}: {
  value: CapabilityForm;
  onChange: (next: CapabilityForm) => void;
  disabled?: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const [token, setToken] = useState("");

  const credentialsQuery = useQuery({
    queryKey: ["build", "git-credentials"],
    queryFn: buildAPI.gitCredentials,
    staleTime: 30_000,
  });
  const credentials = credentialsQuery.data ?? [];
  const githubCred = credentials.find((cred) => cred.host === "github.com");

  const saveCredential = useMutation({
    mutationFn: (rawToken: string) =>
      buildAPI.saveGitCredential({ host: "github.com", token: rawToken }),
    onSuccess: () => {
      setToken("");
      queryClient.invalidateQueries({ queryKey: ["build", "git-credentials"] });
      const current = value;
      if (current.mode === "off") {
        onChange(applyPresetToForm(current, "standard"));
      } else {
        const nextHosts =
          current.mode === "full"
            ? current.hostsText
            : Array.from(
                new Set([
                  "github.com",
                  ...parseLineList(current.hostsText).map((host) => host.toLowerCase()),
                ]),
              ).join("\n");
        onChange({
          ...current,
          hostsText: nextHosts,
          gitEnabled: true,
        });
      }
      toast(t("build.githubSavedHint"), "success");
    },
  });

  const deleteCredential = useMutation({
    mutationFn: (id: number) => buildAPI.deleteGitCredential(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "git-credentials"] });
    },
  });

  const preset = presetFromForm(value);
  const setField = <K extends keyof CapabilityForm>(key: K, next: CapabilityForm[K]) =>
    onChange({ ...value, [key]: next });

  return (
    <div className="space-y-3">
      <div className="grid gap-2 sm:grid-cols-2">
        {PRESETS.map((item) => {
          const selected = preset === item.key;
          return (
            <button
              key={item.key}
              type="button"
              disabled={disabled || item.key === "custom"}
              aria-pressed={selected}
              onClick={() => {
                if (item.key !== "custom") onChange(applyPresetToForm(value, item.key));
              }}
              className={`rounded-[--radius-md] border px-3 py-2 text-left transition-ui ${
                selected
                  ? "border-accent-border bg-accent-soft shadow-card"
                  : "border-line-subtle bg-surface hover:border-line-strong hover:bg-surface-sunken"
              } ${disabled ? "opacity-60" : ""}`}
            >
              <span className="block text-[12px] font-medium text-ink">
                {t(item.labelKey)}
              </span>
              <span className="mt-0.5 block text-[10px] leading-relaxed text-ink-subtle">
                {t(item.descKey)}
              </span>
            </button>
          );
        })}
      </div>

      <div className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken/30 p-3">
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-[--text-sm] font-medium text-ink">{t("build.githubTitle")}</p>
          <StatusBadge tone={githubCred ? "success" : "neutral"} dot>
            {githubCred ? t("build.githubConnected") : t("build.githubDisconnected")}
          </StatusBadge>
        </div>
        <p className="mt-1 text-[11px] leading-relaxed text-ink-subtle">
          {t("build.githubDesc")}
        </p>
        {credentials.length > 0 && (
          <ul className="mt-2 divide-y divide-line-subtle rounded-[--radius-sm] border border-line-subtle bg-surface">
            {credentials.map((cred) => (
              <li key={cred.id} className="flex items-center gap-2 px-2 py-1.5 text-[11px]">
                <span className="min-w-0 flex-1 truncate font-mono">
                  {cred.host} · {cred.credential_hint || "…"}
                </span>
                <button
                  type="button"
                  className="a-btn a-btn-ghost !px-2 !py-0.5 text-danger"
                  disabled={disabled || deleteCredential.isPending}
                  onClick={async () => {
                    const ok = await confirm({
                      title: t("build.gitCredDeleteTitle", { host: cred.host }),
                      message: t("build.gitCredDeleteMessage"),
                      confirmLabel: t("build.gitCredDelete"),
                      tone: "danger",
                    });
                    if (ok) deleteCredential.mutate(cred.id);
                  }}
                >
                  {t("build.gitCredDelete")}
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center">
          <input
            className="a-input min-w-0 flex-1 font-mono text-[11px]"
            type="password"
            autoComplete="off"
            placeholder={t("build.gitCredToken")}
            aria-label={t("build.gitCredToken")}
            value={token}
            disabled={disabled}
            onChange={(event) => setToken(event.target.value)}
          />
          <button
            type="button"
            className="a-btn a-btn-outline shrink-0 !py-1 text-[11px]"
            disabled={disabled || saveCredential.isPending || !token.trim()}
            onClick={() => saveCredential.mutate(token.trim())}
          >
            {saveCredential.isPending ? t("build.gitCredSaving") : t("build.gitCredSave")}
          </button>
        </div>
        <p className="mt-1 text-[10px] leading-relaxed text-ink-subtle">
          {t("build.gitCredTokenHint")}
        </p>
        {saveCredential.isError && (
          <div className="mt-2">
            <ErrorNotice message={(saveCredential.error as Error).message} />
          </div>
        )}
        {deleteCredential.isError && (
          <div className="mt-2">
            <ErrorNotice message={(deleteCredential.error as Error).message} />
          </div>
        )}
      </div>

      <details className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken/20 px-3 py-2">
        <summary className="cursor-pointer select-none text-[11px] font-medium text-ink-muted hover:text-ink">
          {t("build.capsAdvanced")}
        </summary>
        <div className="mt-3 space-y-3">
          <label className="block text-[11px] text-ink-subtle">
            {t("build.capsNetworkMode")}
            <select
              className="a-input mt-1"
              value={value.mode}
              disabled={disabled}
              onChange={(event) => setField("mode", toNetworkMode(event.target.value))}
            >
              <option value="off">{t("build.capsNetworkOff")}</option>
              <option value="allowlist">{t("build.capsNetworkAllowlist")}</option>
              <option value="full">{t("build.capsNetworkFull")}</option>
            </select>
          </label>
          {value.mode === "allowlist" && (
            <div>
              <textarea
                className="a-input min-h-[5rem] font-mono text-[11px]"
                placeholder={t("build.capsHosts")}
                aria-label={t("build.capsHosts")}
                value={value.hostsText}
                disabled={disabled}
                onChange={(event) => setField("hostsText", event.target.value)}
              />
              <p className="mt-1 text-[11px] text-ink-subtle">{t("build.capsHostsHint")}</p>
            </div>
          )}
          {value.mode === "full" && (
            <p className="text-[11px] text-ink-subtle">{t("build.capsFullHint")}</p>
          )}
          <div>
            <textarea
              className="a-input min-h-[4rem] font-mono text-[11px]"
              placeholder={t("build.capsExtraRoots")}
              aria-label={t("build.capsExtraRoots")}
              value={value.extraRootsText}
              disabled={disabled}
              onChange={(event) => setField("extraRootsText", event.target.value)}
            />
            <p className="mt-1 text-[11px] text-ink-subtle">{t("build.capsExtraHint")}</p>
          </div>
          <div className="flex flex-wrap items-center gap-4">
            <label className="flex items-center gap-2 text-[--text-sm] text-ink">
              <input
                type="checkbox"
                checked={value.write}
                disabled={disabled}
                onChange={(event) => setField("write", event.target.checked)}
              />
              {t("build.capsWrite")}
            </label>
            <label className="flex items-center gap-2 text-[--text-sm] text-ink">
              <input
                type="checkbox"
                checked={value.gitEnabled}
                disabled={disabled}
                onChange={(event) => setField("gitEnabled", event.target.checked)}
              />
              {t("build.capsGit")}
            </label>
          </div>
          {value.gitEnabled && (
            <input
              className="a-input"
              placeholder={t("build.capsGitScopes")}
              aria-label={t("build.capsGitScopes")}
              value={value.gitScopesText}
              disabled={disabled}
              onChange={(event) => setField("gitScopesText", event.target.value)}
            />
          )}
        </div>
      </details>
    </div>
  );
}
