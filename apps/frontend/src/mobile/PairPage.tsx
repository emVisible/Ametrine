import { useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { useMutation } from "@tanstack/react-query";
import { mobileAPI } from "../api/mobile";
import { useI18n } from "../i18n/context";
import { useMobileAuthStore } from "../stores/useMobileAuthStore";
import { defaultDeviceName } from "./helpers";

function isAppleTouchDevice(): boolean {
  return (
    typeof navigator !== "undefined" &&
    /iPhone|iPad|iPod/i.test(navigator.userAgent)
  );
}

export function PairPage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const token = useMobileAuthStore((state) => state.token);
  const device = useMobileAuthStore((state) => state.device);
  const setSession = useMobileAuthStore((state) => state.setSession);
  const clear = useMobileAuthStore((state) => state.clear);
  const [code, setCode] = useState(() => params.get("code") || "");
  const [deviceName, setDeviceName] = useState(
    () =>
      defaultDeviceName(
        typeof navigator !== "undefined" ? navigator.userAgent : "",
      ) || t("mobile.defaultDeviceName"),
  );
  const pair = useMutation({
    mutationFn: (input: { code: string; name: string }) =>
      mobileAPI.pair(input.code, input.name),
    onSuccess: (data) => {
      setSession(data);
      navigate("/m", { replace: true });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = code.trim();
    if (!trimmed || pair.isPending) return;
    pair.mutate({ code: trimmed, name: deviceName.trim() });
  };

  if (token) {
    return (
      <div className="flex min-h-[100dvh] items-center justify-center bg-canvas px-4 py-10">
        <section className="a-card w-full max-w-sm space-y-3 p-5 text-center">
          <img
            src="/icons/icon-192.png"
            alt=""
            className="mx-auto h-14 w-14 rounded-[--radius-md]"
          />
          <h1 className="text-[--text-base] font-semibold text-ink">
            {t("mobile.alreadyPairedTitle")}
          </h1>
          <p className="text-[11px] leading-relaxed text-ink-subtle">
            {t("mobile.alreadyPairedDesc", {
              device: device?.name || t("mobile.defaultDeviceName"),
            })}
          </p>
          <div className="flex flex-col gap-2">
            <Link
              to="/m"
              className="a-btn a-btn-primary min-h-[44px] justify-center"
            >
              {t("mobile.goInbox")}
            </Link>
            <button
              type="button"
              className="a-btn a-btn-outline min-h-[44px] justify-center"
              onClick={clear}
            >
              {t("mobile.repair")}
            </button>
          </div>
        </section>
      </div>
    );
  }

  return (
    <div className="flex min-h-[100dvh] items-center justify-center bg-canvas px-4 py-10">
      <form
        onSubmit={submit}
        className="a-card w-full max-w-sm space-y-4 p-5"
        data-testid="mobile-pair-form"
      >
        <div className="text-center">
          <img
            src="/icons/icon-192.png"
            alt=""
            className="mx-auto h-14 w-14 rounded-[--radius-md]"
          />
          <h1 className="mt-2 text-[--text-lg] font-semibold text-ink">
            {t("mobile.pairTitle")}
          </h1>
          <p className="mt-1 text-[11px] leading-relaxed text-ink-subtle">
            {t("mobile.pairDesc")}
          </p>
        </div>
        <label className="block">
          <span className="mb-1 block text-[11px] font-medium text-ink-muted">
            {t("mobile.codeLabel")}
          </span>
          <input
            className="a-input min-h-[44px] font-mono uppercase tracking-wider"
            value={code}
            onChange={(event) => setCode(event.target.value)}
            placeholder={t("mobile.codePlaceholder")}
            autoCapitalize="characters"
            autoCorrect="off"
            autoComplete="one-time-code"
            inputMode="text"
            maxLength={24}
            aria-label={t("mobile.codeLabel")}
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-[11px] font-medium text-ink-muted">
            {t("mobile.deviceNameLabel")}
          </span>
          <input
            className="a-input min-h-[44px]"
            value={deviceName}
            onChange={(event) => setDeviceName(event.target.value)}
            placeholder={t("mobile.deviceNamePlaceholder")}
            maxLength={80}
            aria-label={t("mobile.deviceNameLabel")}
          />
        </label>
        {pair.isError && (
          <p role="alert" className="text-[11px] leading-relaxed text-danger">
            {t("mobile.pairFailed", {
              msg: (pair.error as Error).message,
            })}
          </p>
        )}
        <button
          type="submit"
          className="a-btn a-btn-primary min-h-[44px] w-full justify-center"
          disabled={pair.isPending || !code.trim()}
        >
          {pair.isPending ? t("mobile.pairing") : t("mobile.pairSubmit")}
        </button>
        <p className="text-center text-[10px] leading-relaxed text-ink-subtle">
          {isAppleTouchDevice()
            ? t("mobile.pairIosHint")
            : t("mobile.pairHint")}
        </p>
      </form>
    </div>
  );
}
