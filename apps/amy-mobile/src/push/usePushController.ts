import { useCallback, useEffect, useState } from "react";
import { Platform } from "react-native";
import { useI18n } from "../i18n";
import { useSession } from "../session/store";
import {
  disablePushNotifications,
  enablePushNotifications,
  getPushPermission,
  hasRegisteredPushToken,
} from ".";

export type PushUiState =
  | "checking"
  | "on"
  | "off"
  | "denied"
  | "missing_project"
  | "unsupported"
  | "error";

async function computePushState(): Promise<PushUiState> {
  if (Platform.OS === "web") return "unsupported";
  try {
    const permission = await getPushPermission();
    if (permission === "denied") return "denied";
    if (permission !== "granted") return "off";
    return (await hasRegisteredPushToken()) ? "on" : "off";
  } catch {
    return "off";
  }
}

export function usePushController() {
  const { t, lang } = useI18n();
  const baseUrl = useSession((state) => state.baseUrl);
  const token = useSession((state) => state.token);
  const [state, setState] = useState<PushUiState>("checking");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    setState(await computePushState());
  }, []);

  useEffect(() => {
    let cancelled = false;
    void computePushState().then((next) => {
      if (!cancelled) setState(next);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const enable = useCallback(async () => {
    if (!baseUrl || !token) return;
    setBusy(true);
    setMessage(null);
    const result = await enablePushNotifications({
      baseUrl,
      token,
      lang,
      channelName: t("notifications.channelName"),
    });
    if (result.status === "enabled") {
      setState("on");
    } else if (result.status === "denied") {
      setState("denied");
    } else if (result.status === "missing_project") {
      setState("missing_project");
    } else if (result.status === "unsupported") {
      setState("unsupported");
    } else {
      setState("error");
      setMessage(t("inbox.pushError", { msg: result.message }));
    }
    setBusy(false);
  }, [baseUrl, token, lang, t]);

  const disable = useCallback(async () => {
    if (!baseUrl || !token) return;
    setBusy(true);
    setMessage(null);
    try {
      await disablePushNotifications({ baseUrl, token });
      setState("off");
    } catch (error) {
      setState("error");
      setMessage(
        t("inbox.pushError", {
          msg: error instanceof Error ? error.message : t("error.unknown"),
        }),
      );
    }
    setBusy(false);
  }, [baseUrl, token, t]);

  return { state, message, busy, enable, disable, refresh };
}

export function pushStateMessage(
  state: PushUiState,
  t: ReturnType<typeof useI18n>["t"],
): string | null {
  switch (state) {
    case "denied":
      return t("inbox.pushDenied");
    case "missing_project":
      return t("inbox.pushMissingProject");
    case "unsupported":
      return t("inbox.pushUnsupported");
    default:
      return null;
  }
}
