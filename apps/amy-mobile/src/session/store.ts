import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";
import { create } from "zustand";
import type { MobileDeviceInfo } from "../api/contracts";
import { clearMemorySyncCursor } from "../sync/memorySync";

const TOKEN_KEY = "amy.deviceToken";
const SESSION_KEY = "amy.session";

const secureStore = {
  get: (key: string) => SecureStore.getItemAsync(key),
  set: (key: string, value: string) => SecureStore.setItemAsync(key, value),
  remove: (key: string) => SecureStore.deleteItemAsync(key),
};

const asyncStore = {
  get: (key: string) => AsyncStorage.getItem(key),
  set: (key: string, value: string) => AsyncStorage.setItem(key, value),
  remove: (key: string) => AsyncStorage.removeItem(key),
};

export interface SessionState {
  hydrated: boolean;
  baseUrl: string | null;
  token: string | null;
  device: MobileDeviceInfo | null;
  hydrate: () => Promise<void>;
  setPairing: (input: {
    baseUrl: string;
    token: string;
    device: MobileDeviceInfo;
  }) => Promise<void>;
  setDevice: (device: MobileDeviceInfo) => Promise<void>;
  clearSession: () => Promise<void>;
}

export const useSession = create<SessionState>((set, get) => ({
  hydrated: false,
  baseUrl: null,
  token: null,
  device: null,
  hydrate: async () => {
    try {
      const [raw, token] = await Promise.all([
        asyncStore.get(SESSION_KEY),
        secureStore.get(TOKEN_KEY),
      ]);
      let baseUrl: string | null = null;
      let device: MobileDeviceInfo | null = null;
      if (raw) {
        try {
          const parsed = JSON.parse(raw) as {
            baseUrl?: string;
            device?: MobileDeviceInfo;
          };
          baseUrl = typeof parsed.baseUrl === "string" ? parsed.baseUrl : null;
          device = parsed.device ?? null;
        } catch {
          baseUrl = null;
        }
      }
      if (token && baseUrl) {
        set({ hydrated: true, baseUrl, token, device });
      } else {
        set({ hydrated: true, baseUrl, token: null, device });
      }
    } catch {
      set({ hydrated: true, token: null });
    }
  },
  setPairing: async ({ baseUrl, token, device }) => {
    await clearMemorySyncCursor(baseUrl).catch(() => {});
    await secureStore.set(TOKEN_KEY, token);
    await asyncStore.set(
      SESSION_KEY,
      JSON.stringify({ baseUrl, device }),
    );
    set({ baseUrl, token, device, hydrated: true });
  },
  setDevice: async (device) => {
    const { baseUrl } = get();
    set({ device });
    if (baseUrl) {
      await asyncStore
        .set(SESSION_KEY, JSON.stringify({ baseUrl, device }))
        .catch(() => {});
    }
  },
  clearSession: async () => {
    const { baseUrl } = get();
    try {
      await Promise.all([
        secureStore.remove(TOKEN_KEY),
        asyncStore.remove(SESSION_KEY),
        asyncStore.remove("amy.pushToken"),
        clearMemorySyncCursor(baseUrl),
      ]);
    } catch {
      /* local clear still wins */
    }
    set({ token: null, device: null, baseUrl: null });
  },
}));
