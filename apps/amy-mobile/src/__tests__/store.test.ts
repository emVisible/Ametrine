import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";
import { useSession } from "../session/store";

describe("Amy session store", () => {
  it("stores device token only in SecureStore and keeps baseUrl/device in AsyncStorage", async () => {
    await useSession.getState().setPairing({
      baseUrl: "https://ametrine.example.com",
      token: "amtm_secret_token",
      device: { id: "d1", name: "Amy iPhone" },
    });
    expect(await SecureStore.getItemAsync("amy.deviceToken")).toBe(
      "amtm_secret_token",
    );
    const sessionRaw = await AsyncStorage.getItem("amy.session");
    expect(sessionRaw).toContain("https://ametrine.example.com");
    expect(sessionRaw).not.toContain("amtm_secret_token");

    // 重新水合
    useSession.setState({ hydrated: false, token: null, baseUrl: null, device: null });
    await useSession.getState().hydrate();
    expect(useSession.getState().token).toBe("amtm_secret_token");
    expect(useSession.getState().baseUrl).toBe("https://ametrine.example.com");
    expect(useSession.getState().device?.name).toBe("Amy iPhone");

    // 清理同时删除 token 与推送 token 缓存
    await AsyncStorage.setItem("amy.pushToken", "ExponentPushToken[x]");
    await useSession.getState().clearSession();
    expect(useSession.getState().token).toBeNull();
    expect(await SecureStore.getItemAsync("amy.deviceToken")).toBeNull();
    expect(await AsyncStorage.getItem("amy.session")).toBeNull();
    expect(await AsyncStorage.getItem("amy.pushToken")).toBeNull();
  });

  it("hydrates to unpaired when token is missing", async () => {
    await AsyncStorage.setItem(
      "amy.session",
      JSON.stringify({ baseUrl: "https://ametrine.example.com" }),
    );
    await useSession.getState().hydrate();
    expect(useSession.getState().hydrated).toBe(true);
    expect(useSession.getState().token).toBeNull();
    expect(useSession.getState().baseUrl).toBe("https://ametrine.example.com");
  });
});
