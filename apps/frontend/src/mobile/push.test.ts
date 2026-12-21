import { afterEach, describe, expect, it, vi } from "vitest";
import {
  currentPushSubscription,
  ensurePushSubscription,
  PushSetupError,
  pushLocale,
  pushSupported,
  toPushSubscriptionBody,
  urlBase64ToUint8Array,
} from "./push";

afterEach(() => {
  vi.unstubAllGlobals();
});

function installBrowserPushStubs(options: {
  permission?: NotificationPermission;
  existing?: boolean;
}) {
  const calls: string[] = [];
  const subscription = {
    endpoint: "https://push.example/sub",
    unsubscribe: vi.fn(async () => true),
    toJSON: () => ({
      endpoint: "https://push.example/sub",
      keys: { p256dh: "p256dh-key", auth: "auth-key" },
    }),
  };
  const registration = {
    pushManager: {
      getSubscription: vi.fn(async () => (options.existing ? subscription : null)),
      subscribe: vi.fn(async (opts: PushSubscriptionOptionsInit) => {
        calls.push("subscribe");
        return Object.assign(subscription, { options: opts });
      }),
    },
  };
  const NotificationMock = {
    permission: options.permission ?? "default",
    requestPermission: vi.fn(async () => {
      calls.push("request-permission");
      NotificationMock.permission = "granted";
      return "granted";
    }),
  };
  vi.stubGlobal("window", {
    PushManager: function PushManager() {},
    Notification: NotificationMock,
  });
  vi.stubGlobal("Notification", NotificationMock);
  vi.stubGlobal("navigator", {
    serviceWorker: {
      register: vi.fn(async () => {
        calls.push("register");
        return registration;
      }),
      getRegistration: vi.fn(async () => registration),
    },
  });
  return { calls, registration, subscription, NotificationMock };
}

describe("mobile push helpers", () => {
  it("decodes base64url VAPID keys into bytes", () => {
    expect(Array.from(urlBase64ToUint8Array("AQID"))).toEqual([1, 2, 3]);
    expect(Array.from(urlBase64ToUint8Array("-_8"))).toEqual([251, 255]);
  });

  it("maps locale to subscription locale", () => {
    expect(pushLocale("zh-CN")).toBe("zh-CN");
    expect(pushLocale("en")).toBe("en");
  });

  it("converts PushSubscription.toJSON into flat server body", () => {
    const body = toPushSubscriptionBody(
      {
        toJSON: () => ({
          endpoint: "https://push.example/sub",
          keys: { p256dh: "p", auth: "a" },
        }),
      },
      "zh-CN",
    );
    expect(body).toEqual({
      endpoint: "https://push.example/sub",
      p256dh: "p",
      auth: "a",
      locale: "zh-CN",
    });
    expect(() =>
      toPushSubscriptionBody(
        { toJSON: () => ({ endpoint: "https://push.example/sub", keys: {} }) },
        "zh-CN",
      ),
    ).toThrow(PushSetupError);
  });

  it("requests permission, registers SW and subscribes only when explicitly called", async () => {
    const stubs = installBrowserPushStubs({ permission: "default" });
    expect(pushSupported()).toBe(true);
    const body = await ensurePushSubscription("AQID", "zh-CN");
    expect(stubs.calls).toEqual(["request-permission", "register", "subscribe"]);
    expect(body.endpoint).toBe("https://push.example/sub");
    expect(body.p256dh).toBe("p256dh-key");
    expect(body.locale).toBe("zh-CN");
    const subscribeCall = stubs.registration.pushManager.subscribe.mock.calls[0]?.[0];
    expect(subscribeCall?.userVisibleOnly).toBe(true);
    expect(subscribeCall?.applicationServerKey).toBeInstanceOf(Uint8Array);
  });

  it("reuses an existing browser subscription without subscribing again", async () => {
    const stubs = installBrowserPushStubs({ permission: "granted", existing: true });
    const body = await ensurePushSubscription("AQID", "en");
    expect(stubs.calls).toEqual(["register"]);
    expect(stubs.registration.pushManager.subscribe).not.toHaveBeenCalled();
    expect(body.locale).toBe("en");
    const sub = await currentPushSubscription();
    expect(sub).not.toBeNull();
  });

  it("fails explicitly for denied permission, missing key and unsupported browser", async () => {
    installBrowserPushStubs({ permission: "denied" });
    await expect(ensurePushSubscription("AQID", "zh-CN")).rejects.toMatchObject({
      code: "denied",
    });
    vi.unstubAllGlobals();
    installBrowserPushStubs({ permission: "granted" });
    await expect(ensurePushSubscription(null, "zh-CN")).rejects.toMatchObject({
      code: "missing_key",
    });
    vi.unstubAllGlobals();
    expect(pushSupported()).toBe(false);
    await expect(ensurePushSubscription("AQID", "zh-CN")).rejects.toMatchObject({
      code: "unsupported",
    });
  });
});
