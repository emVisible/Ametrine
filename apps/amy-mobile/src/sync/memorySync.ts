import AsyncStorage from "@react-native-async-storage/async-storage";
import type { MobileMemorySyncResult } from "../api/contracts";

const CURSOR_PREFIX = "amy.memorySync.cursor";

export function memoryCursorKey(baseUrl: string): string {
  return `${CURSOR_PREFIX}:${baseUrl.replace(/\/+$/, "")}`;
}

export async function loadMemorySyncCursor(
  baseUrl: string,
): Promise<string | null> {
  try {
    const value = await AsyncStorage.getItem(memoryCursorKey(baseUrl));
    return value && value.trim() ? value : null;
  } catch {
    return null;
  }
}

export async function saveMemorySyncCursor(
  baseUrl: string,
  cursor: string | null,
): Promise<void> {
  try {
    if (cursor) {
      await AsyncStorage.setItem(memoryCursorKey(baseUrl), cursor);
    } else {
      await AsyncStorage.removeItem(memoryCursorKey(baseUrl));
    }
  } catch {
    // 存储失败不影响本轮同步结果，下轮重新从空游标全量同步
  }
}

export async function clearMemorySyncCursor(
  baseUrl: string | null,
): Promise<void> {
  if (!baseUrl) return;
  await saveMemorySyncCursor(baseUrl, null);
}

export interface MemorySyncOutcome {
  cursor: string | null;
  shouldInvalidate: boolean;
  resync: boolean;
  changed: boolean;
}

/** 聚合同步结果：游标推进 / resync 清空旧游标 / 是否需要失效本地记忆查询。 */
export function applyMemorySyncResult(
  result: MobileMemorySyncResult,
  previousCursor: string | null,
): MemorySyncOutcome {
  const resync = Boolean(result.resync_required);
  const cursor = result.cursor
    ? result.cursor
    : resync
      ? null
      : previousCursor;
  const changed =
    Boolean(result.full) ||
    (result.items?.length ?? 0) > 0 ||
    (result.deleted?.length ?? 0) > 0;
  return {
    cursor,
    shouldInvalidate: resync || changed,
    resync,
    changed,
  };
}
