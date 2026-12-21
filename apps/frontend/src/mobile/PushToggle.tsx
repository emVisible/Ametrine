import { useEffect, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  mobileAPI,
  MobileHttpError,
  MobileUnauthorizedError,
  type MobilePushConfig,
} from "../api/mobile";
import { useI18n } from "../i18n/context";
import { useMobileAuthStore } from "../stores/useMobileAuthStore";
import {
  currentPushSubscription,
  ensurePushSubscription,
  PushSetupError,
  pushLocale,
  pushSupported,
} from "./push";

export function PushToggle({
  config,
}: {
  config: MobilePushConfig | undefined;
}) {
  const { t, lang } = useI18n();
  const token = useMobileAuthStore((state) => state.token);
  const supported = pushSupported();
  const denied =
    supported &&
    typeof Notification !== "undefined" &&
    Notification.permission === "denied";
  const [subscribed, setSubscribed] = useState<boolean | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    if (!config?.push_enabled || !supported || denied) return;
    let cancelled = false;
    void currentPushSubscription()
      .then((sub) => {
        if (!cancelled) setSubscribed(!!sub);
      })
      .catch(() => {
        if (!cancelled) setSubscribed(false);
      });
    return () => {
      cancelled = true;
    };
  }, [config?.push_enabled, supported, denied]);

  const handleError = (error: Error) => {
    if (error instanceof MobileUnauthorizedError) {
      useMobileAuthStore.getState().clear();
      return;
    }
    if (error instanceof PushSetupError) {
      if (error.code === "denied") {
        setActionError(t("mobile.pushDenied"));
        return;
      }
      if (error.code === "unsupported") {
        setActionError(t("mobile.pushUnsupported"));
        return;
      }
    }
    setActionError(t("mobile.pushFailed", { msg: error.message }));
  };

  const enable = useMutation({
    mutationFn: async () => {
      if (!config?.vapid_public_key) throw new PushSetupError("missing_key");
      const body = await ensurePushSubscription(
        config.vapid_public_key,
        pushLocale(lang),
      );
      return mobileAPI.subscribePush(token as string, body);
    },
    onSuccess: () => {
      setActionError(null);
      setSubscribed(true);
    },
    onError: (error: Error) => handleError(error),
  });

  const disable = useMutation({
    mutationFn: async () => {
      const sub = await currentPushSubscription();
      if (!sub) return;
      try {
        await mobileAPI.unsubscribePush(token as string, sub.endpoint);
      } catch (error) {
        if (!(error instanceof MobileHttpError && error.status === 404)) {
          throw error;
        }
      }
      await sub.unsubscribe();
    },
    onSuccess: () => {
      setActionError(null);
      setSubscribed(false);
    },
    onError: (error: Error) => handleError(error),
  });

  if (!config) return null;
  if (!config.push_enabled) {
    return (
      <p
        className="rounded-[--radius-md] border border-line-subtle bg-surface px-3 py-2 text-[11px] leading-relaxed text-ink-subtle"
        data-testid="mobile-push-disabled"
      >
        {config.reason === "invalid_config"
          ? t("mobile.pushDisabledInvalid")
          : t("mobile.pushDisabled")}
      </p>
    );
  }
  if (!supported) {
    return (
      <p
        className="rounded-[--radius-md] border border-line-subtle bg-surface px-3 py-2 text-[11px] leading-relaxed text-ink-subtle"
        data-testid="mobile-push-unsupported"
      >
        {t("mobile.pushUnsupported")}
      </p>
    );
  }
  if (denied) {
    return (
      <p
        role="status"
        className="rounded-[--radius-md] border border-warning-border bg-warning-soft/60 px-3 py-2 text-[11px] leading-relaxed text-warning"
        data-testid="mobile-push-denied"
      >
        {t("mobile.pushDenied")}
      </p>
    );
  }

  const busy = enable.isPending || disable.isPending;
  const on = subscribed === true;
  return (
    <div
      className="flex flex-wrap items-center gap-2 rounded-[--radius-md] border border-line-subtle bg-surface px-3 py-2"
      data-testid="mobile-push-toggle"
    >
      <span
        className={`h-2 w-2 shrink-0 rounded-full ${on ? "bg-success" : "bg-line-strong"}`}
        aria-hidden
      />
      <span className="min-w-0 flex-1 text-[11px] text-ink-muted">
        {on ? t("mobile.pushOn") : t("mobile.pushOff")}
      </span>
      {on ? (
        <button
          type="button"
          className="a-btn a-btn-outline min-h-[44px] !px-3 text-[11px]"
          disabled={busy}
          onClick={() => disable.mutate()}
        >
          {disable.isPending ? t("mobile.pushWorking") : t("mobile.pushDisable")}
        </button>
      ) : (
        <button
          type="button"
          className="a-btn a-btn-outline min-h-[44px] !px-3 text-[11px]"
          disabled={busy || subscribed === null}
          onClick={() => enable.mutate()}
        >
          {enable.isPending ? t("mobile.pushWorking") : t("mobile.pushEnable")}
        </button>
      )}
      {actionError && (
        <p role="alert" className="w-full text-[10px] leading-relaxed text-danger">
          {actionError}
        </p>
      )}
    </div>
  );
}
