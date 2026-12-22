import AsyncStorage from "@react-native-async-storage/async-storage";
import * as Notifications from "expo-notifications";
import {
  PUSH_OPTOUT_KEY,
  PUSH_TOKEN_KEY,
  disablePushNotifications,
  enablePushNotifications,
  getEasProjectId,
  getPushPermission,
  pushSetupErrorMessage,
  routeFromNotificationResponse,
  syncPushRegistration,
} from "../push";

const originalFetch = globalThis.fetch;
const originalProject = process.env.EXPO_PUBLIC_EAS_PROJECT_ID;

afterEach(() => {
  globalThis.fetch = originalFetch;
  if (originalProject === undefined) delete process.env.EXPO_PUBLIC_EAS_PROJECT_ID;
  else process.env.EXPO_PUBLIC_EAS_PROJECT_ID = originalProject;
  jest.clearAllMocks();
});

function mockFetch(data: unknown, status = 200) {
  const calls: { url: string; init?: RequestInit }[] = [];
  globalThis.fetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return {
      ok: status < 400,
      status,
      json: async () => ({ code: 0, message: "ok", data }),
      text: async () => JSON.stringify({ code: status, message: "err", data: null }),
    } as Response;
  }) as unknown as typeof fetch;
  return calls;
}

describe("Amy push registration", () => {
  it("reads EAS project id from env and reports missing project without prompting", async () => {
    delete process.env.EXPO_PUBLIC_EAS_PROJECT_ID;
    expect(getEasProjectId()).toBeNull();
    const result = await enablePushNotifications({
      baseUrl: "https://ametrine.example.com",
      token: "amtm_x",
      lang: "zh",
      channelName: "Amy",
    });
    expect(result).toEqual({ status: "missing_project" });
    expect(Notifications.requestPermissionsAsync).not.toHaveBeenCalled();

    process.env.EXPO_PUBLIC_EAS_PROJECT_ID = "proj-123";
    expect(getEasProjectId()).toBe("proj-123");
  });

  it("requests permission, gets Expo token and registers it on the server", async () => {
    process.env.EXPO_PUBLIC_EAS_PROJECT_ID = "proj-123";
    (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      granted: false,
      status: "undetermined",
    });
    (Notifications.requestPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      granted: true,
      status: "granted",
    });
    (Notifications.getExpoPushTokenAsync as jest.Mock).mockResolvedValueOnce({
      data: "ExponentPushToken[amy-device]",
    });
    const calls = mockFetch({ id: "tok-1", provider: "expo" });
    const result = await enablePushNotifications({
      baseUrl: "https://ametrine.example.com",
      token: "amtm_x",
      lang: "en",
      channelName: "Amy alerts",
    });
    expect(result).toEqual({
      status: "enabled",
      expoToken: "ExponentPushToken[amy-device]",
    });
    expect(Notifications.requestPermissionsAsync).toHaveBeenCalled();
    expect(Notifications.getDevicePushTokenAsync).toHaveBeenCalled();
    expect(Notifications.getExpoPushTokenAsync).toHaveBeenCalledWith({
      projectId: "proj-123",
      devicePushToken: { type: "android", data: "fcm-device-token" },
    });
    const call = calls.find((c) => c.url.endsWith("/api/mobile/push/native-tokens"));
    expect(call).toBeTruthy();
    expect(call?.init?.method).toBe("POST");
    expect((call?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer amtm_x",
    );
    const body = JSON.parse(String(call?.init?.body));
    expect(body).toEqual({
      provider: "expo",
      token: "ExponentPushToken[amy-device]",
      platform: expect.stringMatching(/^(ios|android)$/),
      locale: "en",
    });
    expect(await AsyncStorage.getItem(PUSH_TOKEN_KEY)).toBe(
      "ExponentPushToken[amy-device]",
    );
  });

  it("treats denied-with-canAskAgain as undetermined instead of denied", async () => {
    (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      granted: false,
      status: "denied",
      canAskAgain: true,
    });
    expect(await getPushPermission()).toBe("undetermined");
    (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      granted: false,
      status: "denied",
      canAskAgain: false,
    });
    expect(await getPushPermission()).toBe("denied");
  });

  it("returns denied without registering when permission is refused", async () => {
    process.env.EXPO_PUBLIC_EAS_PROJECT_ID = "proj-123";
    (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      granted: false,
      status: "denied",
      canAskAgain: false,
    });
    const calls = mockFetch({});
    const result = await enablePushNotifications({
      baseUrl: "https://ametrine.example.com",
      token: "amtm_x",
      lang: "zh",
      channelName: "Amy",
    });
    expect(result).toEqual({ status: "denied" });
    expect(calls).toEqual([]);
  });

  it("explains missing Android Firebase config when fetching the Expo token fails", async () => {
    process.env.EXPO_PUBLIC_EAS_PROJECT_ID = "proj-123";
    (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      granted: true,
      status: "granted",
    });
    (Notifications.getExpoPushTokenAsync as jest.Mock).mockRejectedValueOnce(
      new Error(
        "Default FirebaseApp is not initialized in this process com.ametrine.amy.",
      ),
    );
    const calls = mockFetch({});
    const result = await enablePushNotifications({
      baseUrl: "https://ametrine.example.com",
      token: "amtm_x",
      lang: "zh",
      channelName: "Amy",
    });
    expect(result.status).toBe("error");
    if (result.status === "error") {
      expect(result.message).toContain("google-services.json");
    }
    expect(calls).toEqual([]);
  });

  it("explains FCM/GMS timeouts and Expo push timeouts in the user's language", () => {
    expect(pushSetupErrorMessage(new Error("AMY_FCM_TIMEOUT"), "zh")).toContain(
      "Google Play 服务",
    );
    expect(pushSetupErrorMessage(new Error("AMY_FCM_TIMEOUT"), "en")).toContain(
      "HMS Push",
    );
    expect(pushSetupErrorMessage(new Error("AMY_EXPO_TIMEOUT"), "zh")).toContain(
      "exp.host",
    );
  });

  it("unregisters the stored token and clears local push cache", async () => {
    await AsyncStorage.setItem(PUSH_TOKEN_KEY, "ExponentPushToken[amy-device]");
    const calls = mockFetch({ ok: true, id: "tok-1" });
    const result = await disablePushNotifications({
      baseUrl: "https://ametrine.example.com",
      token: "amtm_x",
    });
    expect(result).toEqual({ status: "disabled" });
    expect(calls[0]?.init?.method).toBe("DELETE");
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({
      token: "ExponentPushToken[amy-device]",
    });
    expect(await AsyncStorage.getItem(PUSH_TOKEN_KEY)).toBeNull();
    expect(await AsyncStorage.getItem(PUSH_OPTOUT_KEY)).toBe("1");
  });

  it("does not auto re-register after user disabled or never enabled push", async () => {
    process.env.EXPO_PUBLIC_EAS_PROJECT_ID = "proj-123";
    (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValue({
      granted: true,
      status: "granted",
    });
    const calls = mockFetch({ id: "tok-1" });
    await syncPushRegistration({
      baseUrl: "https://ametrine.example.com",
      token: "amtm_x",
      lang: "zh",
      channelName: "Amy",
    });
    expect(calls).toEqual([]);
    expect(Notifications.getExpoPushTokenAsync).not.toHaveBeenCalled();

    await AsyncStorage.setItem(PUSH_TOKEN_KEY, "ExponentPushToken[old]");
    (Notifications.getExpoPushTokenAsync as jest.Mock).mockResolvedValueOnce({
      data: "ExponentPushToken[new]",
    });
    await syncPushRegistration({
      baseUrl: "https://ametrine.example.com",
      token: "amtm_x",
      lang: "zh",
      channelName: "Amy",
    });
    expect(calls.length).toBe(1);
    expect(JSON.parse(String(calls[0]?.init?.body)).token).toBe(
      "ExponentPushToken[new]",
    );
  });

  it("maps notification response to app route", () => {
    const response = {
      notification: {
        request: {
          identifier: "req-1",
          content: {
            data: { attention_id: "a1", task_id: "t1" },
          },
        },
      },
    } as unknown as Notifications.NotificationResponse;
    expect(routeFromNotificationResponse(response)).toBe("/?attention=a1");
    expect(routeFromNotificationResponse(null)).toBeNull();
  });
});
