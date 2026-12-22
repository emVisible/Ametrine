import { useCallback, useEffect } from "react";
import { AppState, Platform } from "react-native";
import { create } from "zustand";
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

interface PushStoreState {
  state: PushUiState;
  message: string | null;
  busy: boolean;
}

/** 收件箱横幅与设置页共享同一份推送状态，避免两处开关不同步。 */
const usePushStore = create<PushStoreState>(() => ({
  state: "checking",
  message: null,
  busy: false,
}));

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

export function usePushStateValue(): PushUiState {
  return usePushStore((s) => s.state);
}

export function usePushController() {
  const { t, lang } = useI18n();
  const baseUrl = useSession((state) => state.baseUrl);
  const token = useSession((state) => state.token);
  const state = usePushStore((s) => s.state);
  const message = usePushStore((s) => s.message);
  const busy = usePushStore((s) => s.busy);

  const refresh = useCallback(async () => {
    usePushStore.setState({ state: await computePushState() });
  }, []);

  useEffect(() => {
    let cancelled = false;
    usePushStore.setState({ state: "checking", message: null });
    void computePushState().then((next) => {
      if (!cancelled) usePushStore.setState({ state: next });
    });
    const subscription = AppState.addEventListener("change", (next) => {
      if (next === "active") void refresh();
    });
    return () => {
      cancelled = true;
      subscription.remove();
    };
  }, [baseUrl, token, refresh]);

  const enable = useCallback(async () => {
    if (!baseUrl || !token) return;
    usePushStore.setState({ busy: true, message: null });
    const result = await enablePushNotifications({
      baseUrl,
      token,
      lang,
      channelName: t("notifications.channelName"),
    });
    if (result.status === "enabled") {
      usePushStore.setState({ state: "on", message: null, busy: false });
    } else if (result.status === "denied") {
      usePushStore.setState({ state: "denied", message: null, busy: false });
    } else if (result.status === "missing_project") {
      usePushStore.setState({
        state: "missing_project",
        message: null,
        busy: false,
      });
    } else if (result.status === "unsupported") {
      usePushStore.setState({
        state: "unsupported",
        message: null,
        busy: false,
      });
    } else {
      usePushStore.setState({
        state: "error",
        message: t("inbox.pushError", { msg: result.message }),
        busy: false,
      });
    }
  }, [baseUrl, token, lang, t]);

  const disable = useCallback(async () => {
    if (!baseUrl || !token) return;
    usePushStore.setState({ busy: true, message: null });
    try {
      await disablePushNotifications({ baseUrl, token });
      usePushStore.setState({ state: "off", message: null, busy: false });
    } catch (error) {
      usePushStore.setState({
        state: "error",
        message: t("inbox.pushError", {
          msg: error instanceof Error ? error.message : t("error.unknown"),
        }),
        busy: false,
      });
    }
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
