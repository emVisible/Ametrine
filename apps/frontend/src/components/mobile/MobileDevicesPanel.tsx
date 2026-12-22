import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { mobileAdminAPI, type MobilePairingCode } from "../../api/mobile";
import { useConfirm } from "../../hooks/useConfirm";
import { useI18n } from "../../i18n/context";
import { CopyIcon, KeyIcon, TrashIcon } from "../icons";
import { formatCountdown, formatLocalTime } from "../../mobile/helpers";

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* 降级到 execCommand */
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

export function PairingQr({ svg }: { svg?: string | null }) {
  if (!svg) return null;
  return (
    <div
      className="h-[164px] w-[164px] shrink-0 overflow-hidden rounded-[--radius-md] border border-line-subtle bg-white p-2 [&_svg]:h-full [&_svg]:w-full"
      data-testid="mobile-pairing-qr"
      // SVG 仅由本机后端用 segno 根据 pair_url 生成，不接受客户端/用户输入
      dangerouslySetInnerHTML={{ __html: svg }}
    />
  );
}

export function MobileDevicesPanel() {
  const { t } = useI18n();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const [pairing, setPairing] = useState<MobilePairingCode | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [copyNote, setCopyNote] = useState<string | null>(null);
  const [baseUrlInput, setBaseUrlInput] = useState<string | null>(null);

  const devicesQuery = useQuery({
    queryKey: ["mobile", "devices"],
    queryFn: () => mobileAdminAPI.devices(),
    refetchInterval: 5000,
  });
  const effectiveBaseUrl =
    baseUrlInput ?? devicesQuery.data?.pair_base_url ?? "http://localhost:3000";
  const codeMutation = useMutation({
    mutationFn: (baseUrl: string) => mobileAdminAPI.pairingCode(baseUrl),
    onSuccess: (data) => {
      setPairing(data);
      setNowMs(Date.now());
      setCopyNote(null);
    },
  });
  const revoke = useMutation({
    mutationFn: (deviceId: string) => mobileAdminAPI.revokeDevice(deviceId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["mobile", "devices"] });
    },
  });

  useEffect(() => {
    if (!pairing) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [pairing]);

  const countdown = pairing ? formatCountdown(pairing.expires_at, nowMs) : "00:00";
  const expired = !!pairing && countdown === "00:00";
  const push = devicesQuery.data?.push;
  const devices = devicesQuery.data?.devices ?? [];

  const handleCopy = async (value: string, label: string) => {
    const ok = await copyText(value);
    setCopyNote(ok ? t("mobile.copied") : t("mobile.copyFailed"));
    if (ok) {
      window.setTimeout(() => setCopyNote(null), 2000);
    }
    // 让 label 参数保持可读：屏幕阅读器从按钮标题知道复制的是什么
    void label;
  };

  const askRevoke = async (deviceId: string, name: string) => {
    const ok = await confirm({
      title: t("mobile.revokeTitle", { name }),
      message: t("mobile.revokeMessage"),
      confirmLabel: t("mobile.revokeDevice"),
      cancelLabel: t("common.cancel"),
      tone: "danger",
    });
    if (ok) revoke.mutate(deviceId);
  };

  return (
    <section className="a-card divide-y divide-line-subtle px-4" data-testid="mobile-devices-panel">
      <div className="space-y-3 py-4">
        <div>
          <h2 className="text-[--text-sm] font-medium text-ink">
            {t("mobile.settingsPairTitle")}
          </h2>
          <p className="mt-0.5 text-[11px] leading-relaxed text-ink-subtle">
            {t("mobile.settingsPairDesc")}
          </p>
        </div>
        <div className="space-y-2">
          <label className="block">
            <span className="mb-1 block text-[11px] font-medium text-ink-muted">
              {t("mobile.pairBaseLabel")}
            </span>
            <input
              className="a-input min-h-[44px] w-full font-mono text-[12px]"
              aria-label={t("mobile.pairBaseLabel")}
              placeholder="http://localhost:3000"
              value={effectiveBaseUrl}
              onChange={(event) => {
                setBaseUrlInput(event.target.value);
                setPairing(null);
                setCopyNote(null);
              }}
            />
            <span className="mt-1 block text-[10px] leading-relaxed text-ink-subtle">
              {t("mobile.pairBaseHint")}
            </span>
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="a-btn a-btn-primary min-h-[44px]"
              disabled={codeMutation.isPending}
              onClick={() => codeMutation.mutate(effectiveBaseUrl)}
            >
              <KeyIcon className="h-3.5 w-3.5" aria-hidden />
              {codeMutation.isPending
                ? t("mobile.generating")
                : pairing
                  ? t("mobile.regenerateCode")
                  : t("mobile.generateCode")}
            </button>
            {!pairing && (
              <span className="text-[11px] text-ink-subtle">
                {t("mobile.settingsCodeHint")}
              </span>
            )}
          </div>
        </div>
        {codeMutation.isError && (
          <p role="alert" className="text-[11px] leading-relaxed text-danger">
            {t("mobile.generateFailed", {
              msg: (codeMutation.error as Error).message,
            })}
          </p>
        )}
        {pairing && (
          <div
            className="space-y-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken/50 p-3"
            data-testid="mobile-pairing-code"
          >
            {expired ? (
              <p className="text-[12px] font-medium text-warning">
                {t("mobile.codeExpired")}
              </p>
            ) : (
              <div className="flex flex-wrap items-start gap-3">
                {pairing.qr_svg && (
                  <div className="space-y-1">
                    <PairingQr svg={pairing.qr_svg} />
                    <p className="text-center text-[10px] text-ink-subtle">
                      {t("mobile.scanWithAmy")}
                    </p>
                  </div>
                )}
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-[--text-xl] font-semibold tracking-[0.18em] text-ink">
                      {pairing.code}
                    </span>
                    <button
                      type="button"
                      className="a-btn a-btn-outline min-h-[44px] !px-2.5 text-[11px]"
                      onClick={() => void handleCopy(pairing.code, "code")}
                    >
                      <CopyIcon className="h-3.5 w-3.5" aria-hidden />
                      {t("mobile.copyCode")}
                    </button>
                    <span className="text-[11px] text-ink-subtle tnum">
                      {t("mobile.codeCountdown", { time: countdown })}
                    </span>
                  </div>
                  <p className="text-[10px] leading-relaxed text-ink-subtle">
                    {t("mobile.settingsCodeOneTime")}
                  </p>
                </div>
              </div>
            )}
            {pairing.pair_url ? (
              <div className="flex flex-wrap items-center gap-2 border-t border-line-subtle pt-2">
                <code className="min-w-0 flex-1 break-all text-[10px] text-ink-muted">
                  {pairing.pair_url}
                </code>
                <button
                  type="button"
                  className="a-btn a-btn-outline min-h-[44px] !px-2.5 text-[11px]"
                  disabled={expired}
                  onClick={() => void handleCopy(pairing.pair_url as string, "link")}
                >
                  <CopyIcon className="h-3.5 w-3.5" aria-hidden />
                  {t("mobile.copyLink")}
                </button>
              </div>
            ) : devicesQuery.data?.pair_url_configured === false ? (
              <p className="border-t border-line-subtle pt-2 text-[10px] leading-relaxed text-ink-subtle">
                {t("mobile.settingsNoPublicUrl")}
              </p>
            ) : null}
            {copyNote && (
              <p role="status" className="text-[10px] text-ink-subtle">
                {copyNote}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="space-y-2 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[--text-sm] font-medium text-ink">
            {t("mobile.settingsDevicesTitle")}
          </h2>
          <span className="text-[11px] text-ink-subtle">
            {devices.length}
          </span>
        </div>
        {push && !push.push_enabled && (
          <p
            role="status"
            className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken/60 px-2.5 py-2 text-[10px] leading-relaxed text-ink-subtle"
          >
            {push.reason === "invalid_config"
              ? t("mobile.pushDisabledInvalid")
              : t("mobile.settingsPushDisabled")}
          </p>
        )}
        {push?.push_enabled && (
          <p className="text-[10px] leading-relaxed text-ink-subtle">
            {t("mobile.settingsPushReady")}
          </p>
        )}
        {push?.native_push?.enabled && (
          <p
            className="text-[10px] leading-relaxed text-ink-subtle"
            data-testid="native-push-ready"
          >
            {t("mobile.settingsNativePushReady")}
          </p>
        )}
        {devicesQuery.isLoading && devices.length === 0 && (
          <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
        )}
        {devicesQuery.isError && (
          <p role="alert" className="text-[11px] leading-relaxed text-danger">
            {t("mobile.devicesFailed", {
              msg: (devicesQuery.error as Error).message,
            })}
          </p>
        )}
        {devicesQuery.data && devices.length === 0 && (
          <p className="text-[11px] text-ink-subtle">
            {t("mobile.devicesEmpty")}
          </p>
        )}
        {revoke.isError && (
          <p role="alert" className="text-[11px] leading-relaxed text-danger">
            {t("mobile.revokeFailed", {
              msg: (revoke.error as Error).message,
            })}
          </p>
        )}
        {devices.length > 0 && (
          <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
            {devices.map((device) => (
              <li
                key={device.id}
                className="flex flex-wrap items-center gap-2 px-3 py-2.5"
              >
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[12px] font-medium text-ink">
                    {device.name}
                  </p>
                  <p className="mt-0.5 text-[10px] leading-relaxed text-ink-subtle">
                    {t("mobile.deviceMeta", {
                      created: formatLocalTime(device.created_at),
                      seen: device.last_seen_at
                        ? formatLocalTime(device.last_seen_at)
                        : t("mobile.neverSeen"),
                    })}
                    {device.push_subscriptions
                      ? ` · ${t("mobile.devicePushCount", {
                          n: device.push_subscriptions,
                        })}`
                      : ""}
                    {device.push_tokens
                      ? ` · ${t("mobile.deviceNativePushCount", {
                          n: device.push_tokens,
                        })}`
                      : ""}
                  </p>
                </div>
                <button
                  type="button"
                  className="a-btn a-btn-outline min-h-[44px] !py-1 text-[11px] text-danger"
                  disabled={revoke.isPending}
                  onClick={() => void askRevoke(device.id, device.name)}
                >
                  <TrashIcon className="h-3.5 w-3.5" aria-hidden />
                  {t("mobile.revokeDevice")}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
