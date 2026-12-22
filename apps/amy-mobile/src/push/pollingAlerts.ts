import * as Notifications from "expo-notifications";
import { useEffect, useRef } from "react";
import { Platform } from "react-native";
import { useInboxQuery } from "../hooks/queries";
import { useI18n } from "../i18n";
import { useSession } from "../session/store";
import { AMY_ANDROID_CHANNEL, isPushOptedOut } from ".";
import { usePushStateValue } from "./usePushController";

export function findNewAttentionIds(
  seen: ReadonlySet<string>,
  ids: readonly string[],
): string[] {
  return ids.filter((id) => !seen.has(id));
}

/**
 * 轮询兜底：远程推送到不了时（如无可用 FCM/GMS 的华为机），
 * 前台 4s 轮询发现新的待处理注意力就发一条通用标题的本地通知。
 * 远程推送已开启或用户主动关闭过通知时不重复提醒。
 */
export function usePollingAlerts(): void {
  const { t } = useI18n();
  const token = useSession((state) => state.token);
  const baseUrl = useSession((state) => state.baseUrl);
  const pushState = usePushStateValue();
  const inbox = useInboxQuery();
  const seen = useRef<Set<string> | null>(null);

  useEffect(() => {
    if (!token || !baseUrl) {
      seen.current = null;
      return;
    }
    const data = inbox.data;
    if (!data) return;
    const ids = data.attentions.map((item) => item.id);
    if (seen.current === null) {
      seen.current = new Set(ids);
      return;
    }
    const fresh = findNewAttentionIds(seen.current, ids);
    seen.current = new Set(ids);
    if (fresh.length === 0) return;
    if (pushState === "on" || pushState === "checking") return;
    if (Platform.OS === "web") return;
    let cancelled = false;
    void (async () => {
      try {
        if (await isPushOptedOut()) return;
        const perms = await Notifications.getPermissionsAsync();
        if (cancelled) return;
        if (!(perms.granted || perms.status === "granted")) return;
        await Notifications.scheduleNotificationAsync({
          content: {
            title: t("notify.pollTitle", { count: fresh.length }),
            body: "",
            data: { attention_id: fresh[0], url: "/" },
          },
          trigger:
            Platform.OS === "android"
              ? { channelId: AMY_ANDROID_CHANNEL }
              : null,
        });
      } catch {
        /* 兜底提醒失败不打扰用户 */
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [baseUrl, inbox.data, pushState, t, token]);
}
