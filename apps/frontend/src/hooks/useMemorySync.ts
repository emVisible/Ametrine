// 个人记忆增量同步：多端/多标签页以服务端账本游标为准，近实时刷新本地记忆查询。
// 游标存 localStorage；重连、离线后补拉增量；物理擦除导致哈希链重算时自动全量重拉。
import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { personalAPI } from "../api/personal";

const CURSOR_KEY = "ametrine.memorySync.cursor";

export function useMemorySync(enabled = true, intervalMs = 6000) {
  const queryClient = useQueryClient();
  const cursorRef = useRef<string | null>(null);
  const runningRef = useRef(false);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      cursorRef.current = window.localStorage.getItem(CURSOR_KEY);
    } catch {
      // localStorage unavailable (private mode); memory sync still works in-memory.
    }
  }, []);

  useEffect(() => {
    if (!enabled || typeof window === "undefined") return;
    let cancelled = false;
    const tick = async () => {
      if (cancelled || runningRef.current) return;
      if (typeof document !== "undefined" && document.visibilityState === "hidden") {
        return;
      }
      runningRef.current = true;
      try {
        const result = await personalAPI.memorySync(cursorRef.current);
        if (cancelled) return;
        if (result.cursor) {
          cursorRef.current = result.cursor;
          try {
            window.localStorage.setItem(CURSOR_KEY, result.cursor);
          } catch {
            // ignore storage failures
          }
        }
        const changed =
          result.items.length > 0 || result.deleted.length > 0 || result.resync_required;
        if (changed && (!result.full || result.resync_required)) {
          await queryClient.invalidateQueries({ queryKey: ["personal"] });
        }
      } catch {
        // Offline/unreachable is expected for local-first clients; keep polling on next tick/focus.
      } finally {
        runningRef.current = false;
      }
    };
    void tick();
    const timer = window.setInterval(() => void tick(), Math.max(2000, intervalMs));
    const onWake = () => {
      if (document.visibilityState === "visible") void tick();
    };
    document.addEventListener("visibilitychange", onWake);
    window.addEventListener("focus", onWake);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onWake);
      window.removeEventListener("focus", onWake);
    };
  }, [enabled, intervalMs, queryClient]);
}
