/**
 * Isla 统一入口的特性开关（默认关闭，主人明确验收前不影响旧界面）。
 * 通过 localStorage 开启：ametrine.isla.unified-entry = "1"；关闭为 "0"。
 */
export const ISLA_UNIFIED_ENTRY_KEY = "ametrine.isla.unified-entry";

export function isIslaUnifiedEntryEnabled(): boolean {
  try {
    if (typeof window === "undefined") return false;
    return window.localStorage.getItem(ISLA_UNIFIED_ENTRY_KEY) === "1";
  } catch {
    return false;
  }
}

export function setIslaUnifiedEntryEnabled(enabled: boolean): void {
  try {
    if (typeof window === "undefined") return;
    window.localStorage.setItem(ISLA_UNIFIED_ENTRY_KEY, enabled ? "1" : "0");
  } catch {
    /* localStorage 不可用时保持默认关闭 */
  }
}
