import { useEffect, useMemo, useRef } from "react";
import { AppState, type AppStateStatus } from "react-native";
import { useQueryClient } from "@tanstack/react-query";
import { createAmyApi } from "../api/client";
import { useSession } from "../session/store";
import {
  applyMemorySyncResult,
  loadMemorySyncCursor,
  saveMemorySyncCursor,
} from "../sync/memorySync";

/**
 * 个人记忆增量同步：仅在记忆页聚焦且 App 前台时轮询 `/api/mobile/memory/sync`，
 * 有变更/删除或服务端要求重同步时失效并刷新 React Query 记忆缓存。
 */
export function useMemorySync(enabled = true, intervalMs = 10_000) {
  const baseUrl = useSession((state) => state.baseUrl);
  const token = useSession((state) => state.token);
  const queryClient = useQueryClient();
  const api = useMemo(
    () => (baseUrl && token ? createAmyApi(baseUrl, token) : null),
    [baseUrl, token],
  );
  const cursorRef = useRef<string | null>(null);
  const runningRef = useRef(false);

  useEffect(() => {
    if (!enabled || !api || !baseUrl) return;
    let cancelled = false;
    let timer: ReturnType<typeof setInterval> | null = null;
    let loaded = false;

    const tick = async () => {
      if (cancelled || runningRef.current) return;
      if (AppState.currentState !== "active") return;
      runningRef.current = true;
      try {
        if (!loaded) {
          cursorRef.current = await loadMemorySyncCursor(baseUrl);
          loaded = true;
        }
        if (cancelled) return;
        const result = await api.memorySync(cursorRef.current);
        if (cancelled) return;
        const outcome = applyMemorySyncResult(result, cursorRef.current);
        cursorRef.current = outcome.cursor;
        await saveMemorySyncCursor(baseUrl, outcome.cursor);
        if (cancelled) return;
        if (outcome.shouldInvalidate) {
          void queryClient.invalidateQueries({ queryKey: ["amy", "memory"] });
        }
      } catch {
        // 离线/后端不可达：保留游标，下一轮或回前台再试
      } finally {
        runningRef.current = false;
      }
    };

    const stop = () => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
    };
    const start = () => {
      if (timer !== null) return;
      void tick();
      timer = setInterval(() => void tick(), Math.max(3000, intervalMs));
    };
    if (AppState.currentState === "active") start();
    const onChange = (state: AppStateStatus) => {
      if (cancelled) return;
      if (state === "active") start();
      else stop();
    };
    const sub = AppState.addEventListener("change", onChange);
    return () => {
      cancelled = true;
      stop();
      sub.remove();
    };
  }, [enabled, api, baseUrl, intervalMs, queryClient]);
}
