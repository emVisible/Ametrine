import AsyncStorage from "@react-native-async-storage/async-storage";
import Constants from "expo-constants";
import * as Notifications from "expo-notifications";
import { AndroidImportance } from "expo-notifications";
import { Platform } from "react-native";
import { AmyApiError, AmyUnauthorizedError, createAmyApi } from "../api/client";
import { resolveNotificationRoute } from "../helpers/pairing";
import { useSession } from "../session/store";

export const PUSH_TOKEN_KEY = "amy.pushToken";
export const PUSH_OPTOUT_KEY = "amy.pushDisabled";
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

function withTimeout<T>(promise: Promise<T>, ms: number, marker: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(marker)), ms);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (error) => {
        clearTimeout(timer);
        reject(error);
      },
    );
  });
}

/** 将原生推送初始化错误翻成可执行提示（缺 Firebase、GMS 超时、Expo 服务不可达）。 */
export function pushSetupErrorMessage(
  error: unknown,
  lang: "zh" | "en",
): string {
  const raw = error instanceof Error && error.message ? error.message : "";
  if (raw === "AMY_FCM_TIMEOUT") {
    return lang === "en"
      ? "Timed out getting the FCM device token: Google Play services didn't respond or Google services are unreachable. Allow Google Play services to run in the background (use a VPN if needed); Huawei devices without usable GMS need HMS Push instead of FCM."
      : "获取 FCM 设备令牌超时：手机上的 Google Play 服务没有响应，或暂时连不上 Google 服务。请允许 Google Play 服务后台运行/确认网络代理；若设备没有可用的 GMS（如纯华为环境），FCM 推送不可用，需要改用华为推送（HMS）。";
  }
  if (/Firebase|google-services/i.test(raw)) {
    return lang === "en"
      ? "Firebase isn't configured for Android yet: add google-services.json to apps/amy-mobile/ (see docs/compat/AMY_MOBILE.md §4), rebuild the app, then enable notifications again."
      : "Android 端尚未配置 Firebase：请将 google-services.json 放到 apps/amy-mobile/（见 docs/compat/AMY_MOBILE.md §4）并重新安装应用后再开启通知。";
  }
  if (raw === "AMY_CHANNEL_TIMEOUT") {
    return lang === "en"
      ? "Timed out setting up the Android notification channel. Please try again."
      : "初始化 Android 通知渠道超时，请重试。";
  }
  if (raw === "AMY_EXPO_TIMEOUT") {
    return lang === "en"
      ? "Timed out reaching Expo Push services (exp.host). Check this phone's network or proxy and try again."
      : "连接 Expo 推送服务（exp.host）超时：请检查手机网络或代理后重试。";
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
    await withTimeout(
      setupAndroidChannel(args.channelName),
      6000,
      "AMY_CHANNEL_TIMEOUT",
    );
    const permission = await getPushPermission();
    if (permission === "denied") return { status: "denied" };
    let granted = permission === "granted";
    if (!granted) {
      const requested = await Notifications.requestPermissionsAsync();
      granted = requested.granted || requested.status === "granted";
    }
    if (!granted) return { status: "denied" };
    // 先单独限时取 FCM 设备令牌：无 GMS 的华为机/Google 服务不通时会一直挂起，不能无限转圈。
    const devicePushToken = await withTimeout(
      Notifications.getDevicePushTokenAsync(),
      8000,
      "AMY_FCM_TIMEOUT",
    );
    const pushToken = await withTimeout(
      Notifications.getExpoPushTokenAsync({ projectId, devicePushToken }),
      12000,
      "AMY_EXPO_TIMEOUT",
    );
    const expoToken = pushToken.data;
    const platform = Platform.OS === "ios" ? "ios" : "android";
    await createAmyApi(args.baseUrl, args.token).subscribeNativePush({
      provider: "expo",
      token: expoToken,
      platform,
      locale: args.lang === "en" ? "en" : "zh-CN",
    });
    await AsyncStorage.setItem(PUSH_TOKEN_KEY, expoToken);
    await AsyncStorage.removeItem(PUSH_OPTOUT_KEY);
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
  if (!stored) {
    await AsyncStorage.setItem(PUSH_OPTOUT_KEY, "1");
    return { status: "disabled" };
  }
  try {
    await createAmyApi(args.baseUrl, args.token).unsubscribeNativePush(stored);
  } catch (error) {
    if (!(error instanceof AmyApiError && error.status === 404)) throw error;
  }
  await AsyncStorage.removeItem(PUSH_TOKEN_KEY);
  await AsyncStorage.setItem(PUSH_OPTOUT_KEY, "1");
  return { status: "disabled" };
}

/** 用户主动关闭过通知后，轮询兜底的本地提醒也保持静默，直到再次开启。 */
export async function isPushOptedOut(): Promise<boolean> {
  try {
    return (await AsyncStorage.getItem(PUSH_OPTOUT_KEY)) === "1";
  } catch {
    return false;
  }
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
