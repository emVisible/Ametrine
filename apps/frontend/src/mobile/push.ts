// src/mobile/push.ts
// Web Push 订阅的浏览器侧封装：只在用户主动开启时请求权限/注册 SW/订阅并上报。
import type { MobilePushSubscribeBody } from "../api/mobile";

export class PushSetupError extends Error {
  code: "unsupported" | "denied" | "missing_key" | "invalid_subscription";
  constructor(
    code: "unsupported" | "denied" | "missing_key" | "invalid_subscription",
    message?: string,
  ) {
    super(message || code);
    this.name = "PushSetupError";
    this.code = code;
  }
}

export function pushSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof navigator !== "undefined" &&
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window
  );
}

export function pushLocale(lang: string): string {
  return lang === "en" ? "en" : "zh-CN";
}

export function urlBase64ToUint8Array(base64: string): Uint8Array {
  const padding = "=".repeat((4 - (base64.length % 4)) % 4);
  const normalized = (base64 + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(normalized);
  const output = new Uint8Array(raw.length);
  for (let index = 0; index < raw.length; index += 1) {
    output[index] = raw.charCodeAt(index);
  }
  return output;
}

interface PushSubscriptionLike {
  toJSON: () => {
    endpoint?: string;
    keys?: { p256dh?: string; auth?: string };
  };
}

export function toPushSubscriptionBody(
  subscription: PushSubscriptionLike,
  locale: string,
): MobilePushSubscribeBody {
  const json = subscription.toJSON();
  const p256dh = json.keys?.p256dh;
  const auth = json.keys?.auth;
  if (!json.endpoint || !p256dh || !auth) {
    throw new PushSetupError("invalid_subscription");
  }
  return { endpoint: json.endpoint, p256dh, auth, locale };
}

const SW_URL = "/mobile-sw.js";

export async function registerMobileServiceWorker(): Promise<ServiceWorkerRegistration> {
  if (!pushSupported()) throw new PushSetupError("unsupported");
  return navigator.serviceWorker.register(SW_URL);
}

export async function currentPushSubscription(): Promise<PushSubscription | null> {
  if (!pushSupported()) return null;
  try {
    const registration = await navigator.serviceWorker.getRegistration();
    if (!registration) return null;
    return await registration.pushManager.getSubscription();
  } catch {
    return null;
  }
}

export async function ensurePushSubscription(
  vapidPublicKey: string | null,
  locale: string,
): Promise<MobilePushSubscribeBody> {
  if (!pushSupported()) throw new PushSetupError("unsupported");
  if (!vapidPublicKey) throw new PushSetupError("missing_key");
  if (Notification.permission === "denied") throw new PushSetupError("denied");
  if (Notification.permission !== "granted") {
    const permission = await Notification.requestPermission();
    if (permission !== "granted") throw new PushSetupError("denied");
  }
  const registration = await registerMobileServiceWorker();
  let subscription = await registration.pushManager.getSubscription();
  if (!subscription) {
    subscription = await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(vapidPublicKey) as BufferSource,
    });
  }
  return toPushSubscriptionBody(subscription as unknown as PushSubscriptionLike, locale);
}
