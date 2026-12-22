import AsyncStorage from "@react-native-async-storage/async-storage";
import Constants from "expo-constants";
import * as Notifications from "expo-notifications";
import { AndroidImportance } from "expo-notifications";
import { Platform } from "react-native";
import { AmyApiError, AmyUnauthorizedError, createAmyApi } from "../api/client";
import { resolveNotificationRoute } from "../helpers/pairing";
import { useSession } from "../session/store";

export const PUSH_TOKEN_KEY = "amy.pushToken";
export const AMY_ANDROID_CHANNEL = "amy-attention";

export type EnablePushResult =
  | { status: "enabled"; expoToken: string }
  | { status: "denied" }
  | { status: "missing_project" }
  | { status: "unsupported" }
  | { status: "error"; message: string };

export function configureNotificationHandler(): void {
  Notifications.setNotificationHandler({
    handleNotification: async () => ({
      shouldShowBanner: true,
      shouldShowList: true,
      shouldPlaySound: true,
      shouldSetBadge: false,
    }),
  });
}

export function getEasProjectId(): string | null {
  const env = process.env.EXPO_PUBLIC_EAS_PROJECT_ID;
  if (typeof env === "string" && env.trim()) return env.trim();
  const extra = (Constants.expoConfig?.extra ?? {}) as {
    eas?: { projectId?: unknown };
  };
  const id = extra.eas?.projectId;
  return typeof id === "string" && id.trim() ? id.trim() : null;
}

export async function setupAndroidChannel(channelName: string): Promise<void> {
  if (Platform.OS !== "android") return;
  await Notifications.setNotificationChannelAsync(AMY_ANDROID_CHANNEL, {
    name: channelName,
    importance: AndroidImportance.HIGH,
    lightColor: "#5a4bd4",
    vibrationPattern: [0, 250, 250, 250],
  });
}

export async function getPushPermission(): Promise<
  "granted" | "denied" | "undetermined"
> {
  if (Platform.OS === "web") return "denied";
  const perms = await Notifications.getPermissionsAsync();
  if (perms.granted || perms.status === "granted") return "granted";
  // Android 13+ 首次安装时 POST_NOTIFICATIONS 尚未申请，系统会先报告 denied 但 canAskAgain=true；
  // 只有系统不再允许弹窗（canAskAgain=false）才算真正被拒绝。
  if (perms.status === "denied" && perms.canAskAgain === false) {
    return "denied";
  }
  return "undetermined";
}

/** 将原生推送初始化错误翻成可执行提示（尤其是 Android 缺 google-services.json）。 */
export function pushSetupErrorMessage(
  error: unknown,
  lang: "zh" | "en",
): string {
  const raw = error instanceof Error && error.message ? error.message : "";
  if (/Firebase|google-services/i.test(raw)) {
    return lang === "en"
      ? "Firebase isn't configured for Android yet: add google-services.json to apps/amy-mobile/ (see docs/compat/AMY_MOBILE.md §4), rebuild the app, then enable notifications again."
      : "Android 端尚未配置 Firebase：请将 google-services.json 放到 apps/amy-mobile/（见 docs/compat/AMY_MOBILE.md §4）并重新安装应用后再开启通知。";
  }
  return raw || (lang === "en" ? "Unknown error" : "未知错误");
}

/** 仅由用户主动点击「开启通知」触发：请求权限、取 Expo token 并登记到 Ametrine。 */
export async function enablePushNotifications(args: {
  baseUrl: string;
  token: string;
  platform?: string;
  lang: "zh" | "en";
  channelName: string;
}): Promise<EnablePushResult> {
  if (Platform.OS === "web") return { status: "unsupported" };
  const projectId = getEasProjectId();
  if (!projectId) return { status: "missing_project" };
  try {
    await setupAndroidChannel(args.channelName);
    const permission = await getPushPermission();
    if (permission === "denied") return { status: "denied" };
    let granted = permission === "granted";
    if (!granted) {
      const requested = await Notifications.requestPermissionsAsync();
      granted = requested.granted || requested.status === "granted";
    }
    if (!granted) return { status: "denied" };
    const pushToken = await Notifications.getExpoPushTokenAsync({ projectId });
    const expoToken = pushToken.data;
    const platform = Platform.OS === "ios" ? "ios" : "android";
    await createAmyApi(args.baseUrl, args.token).subscribeNativePush({
      provider: "expo",
      token: expoToken,
      platform,
      locale: args.lang === "en" ? "en" : "zh-CN",
    });
    await AsyncStorage.setItem(PUSH_TOKEN_KEY, expoToken);
    return { status: "enabled", expoToken };
  } catch (error) {
    if (error instanceof AmyUnauthorizedError) {
      await useSession.getState().clearSession();
    }
    return {
      status: "error",
      message: pushSetupErrorMessage(error, args.lang),
    };
  }
}

export async function disablePushNotifications(args: {
  baseUrl: string;
  token: string;
}): Promise<{ status: "disabled" }> {
  const stored = await AsyncStorage.getItem(PUSH_TOKEN_KEY);
  if (!stored) return { status: "disabled" };
  try {
    await createAmyApi(args.baseUrl, args.token).unsubscribeNativePush(stored);
  } catch (error) {
    if (!(error instanceof AmyApiError && error.status === 404)) throw error;
  }
  await AsyncStorage.removeItem(PUSH_TOKEN_KEY);
  return { status: "disabled" };
}

/** 已在本地启用过推送时才刷新 token 登记；用户主动关闭/退出后即使系统权限仍开着也不会自动重开。 */
export async function syncPushRegistration(args: {
  baseUrl: string;
  token: string;
  lang: "zh" | "en";
  channelName: string;
}): Promise<void> {
  if (Platform.OS === "web") return;
  const projectId = getEasProjectId();
  if (!projectId) return;
  if (!(await hasRegisteredPushToken())) return;
  try {
    if ((await getPushPermission()) !== "granted") return;
    const pushToken = await Notifications.getExpoPushTokenAsync({ projectId });
    await createAmyApi(args.baseUrl, args.token).subscribeNativePush({
      provider: "expo",
      token: pushToken.data,
      platform: Platform.OS === "ios" ? "ios" : "android",
      locale: args.lang === "en" ? "en" : "zh-CN",
    });
    await AsyncStorage.setItem(PUSH_TOKEN_KEY, pushToken.data);
  } catch {
    /* 后台同步失败不打扰；用户可在设置页手动开启查看错误 */
  }
}

export function routeFromNotificationResponse(
  response: Notifications.NotificationResponse | null | undefined,
): string | null {
  if (!response) return null;
  const data = response.notification.request.content.data as
    | Record<string, unknown>
    | null
    | undefined;
  return resolveNotificationRoute(data);
}

export async function hasRegisteredPushToken(): Promise<boolean> {
  try {
    return !!(await AsyncStorage.getItem(PUSH_TOKEN_KEY));
  } catch {
    return false;
  }
}

export { resolveNotificationRoute };
