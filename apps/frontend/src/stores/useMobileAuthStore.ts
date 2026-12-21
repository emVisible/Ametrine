// src/stores/useMobileAuthStore.ts
// 移动 PWA 独立会话：只存配对换来的设备令牌与设备摘要，绝不复用桌面 useAuthStore/JWT。
import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { MobileDeviceInfo, MobilePairResult } from "../api/mobile";

interface MobileAuthState {
  token: string | null;
  device: MobileDeviceInfo | null;
  setSession: (data: MobilePairResult) => void;
  setDevice: (device: MobileDeviceInfo) => void;
  clear: () => void;
}

export const useMobileAuthStore = create<MobileAuthState>()(
  persist(
    (set) => ({
      token: null,
      device: null,
      setSession: (data) => set({ token: data.token, device: data.device }),
      setDevice: (device) => set({ device }),
      clear: () => set({ token: null, device: null }),
    }),
    { name: "ametrine-mobile-auth" },
  ),
);

export default useMobileAuthStore;
