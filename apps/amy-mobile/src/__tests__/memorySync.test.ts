import AsyncStorage from "@react-native-async-storage/async-storage";
import { createAmyApi } from "../api/client";
import {
  applyMemorySyncResult,
  clearMemorySyncCursor,
  loadMemorySyncCursor,
  memoryCursorKey,
  saveMemorySyncCursor,
} from "../sync/memorySync";
import { useSession } from "../session/store";

function baseResult(overrides: Record<string, unknown> = {}) {
  return {
    cursor: "v1:4:abcdef0123456789",
    full: false,
    resync_required: false,
    has_more: false,
    truncated: false,
    items: [],
    deleted: [],
    events: [],
    head_seq: 4,
    server_time: "2026-12-30T12:00:00+00:00",
    ...overrides,
  } as Parameters<typeof applyMemorySyncResult>[0];
}

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

describe("Amy memory sync helpers", () => {
  it("stores cursor per baseUrl and clears it", async () => {
    expect(memoryCursorKey("https://a.test/")).toBe(
      "amy.memorySync.cursor:https://a.test",
    );
    await saveMemorySyncCursor("https://a.test", "v1:2:abcdef0123456789");
    expect(await loadMemorySyncCursor("https://a.test/")).toBe(
      "v1:2:abcdef0123456789",
    );
    await clearMemorySyncCursor("https://a.test");
    expect(await loadMemorySyncCursor("https://a.test")).toBeNull();
  });

  it("advances cursor and invalidates only on changes", () => {
    const quiet = applyMemorySyncResult(baseResult(), "v1:2:aaaaaaaaaaaaaaaa");
    expect(quiet).toEqual({
      cursor: "v1:4:abcdef0123456789",
      shouldInvalidate: false,
      resync: false,
      changed: false,
    });
    const changed = applyMemorySyncResult(
      baseResult({ items: [{ id: "m1" }] }),
      "v1:2:aaaaaaaaaaaaaaaa",
    );
    expect(changed.shouldInvalidate).toBe(true);
    const deleted = applyMemorySyncResult(
      baseResult({ deleted: ["m1"] }),
      "v1:2:aaaaaaaaaaaaaaaa",
    );
    expect(deleted.shouldInvalidate).toBe(true);
  });

  it("resets invalid cursor on resync_required and full snapshot", () => {
    const outcome = applyMemorySyncResult(
      baseResult({ resync_required: true, full: true, items: [{ id: "m1" }] }),
      "bogus-cursor",
    );
    expect(outcome).toMatchObject({
      cursor: "v1:4:abcdef0123456789",
      shouldInvalidate: true,
      resync: true,
    });
    const cleared = applyMemorySyncResult(
      baseResult({ resync_required: true, cursor: "" }),
      "bogus-cursor",
    );
    expect(cleared.cursor).toBeNull();
    expect(cleared.shouldInvalidate).toBe(true);
  });

  it("calls mobile memory sync endpoint with persisted cursor and clears on logout", async () => {
    const calls: string[] = [];
    globalThis.fetch = jest.fn(async (input: RequestInfo | URL) => {
      calls.push(String(input));
      return {
        ok: true,
        status: 200,
        json: async () => ({
          code: 0,
          message: "ok",
          data: baseResult(),
        }),
      } as Response;
    }) as unknown as typeof fetch;
    const api = createAmyApi("https://a.test", "amtm_token");
    const result = await api.memorySync("v1:2:abcdef0123456789");
    expect(result.cursor).toBe("v1:4:abcdef0123456789");
    expect(calls[0]).toContain("/api/mobile/memory/sync?");
    expect(calls[0]).toContain("cursor=v1%3A2%3Aabcdef0123456789");
    expect(calls[0]).toContain("limit=200");

    await useSession.getState().setPairing({
      baseUrl: "https://a.test",
      token: "amtm_token",
      device: { id: "d1", name: "Amy iPhone" },
    });
    await saveMemorySyncCursor("https://a.test", "v1:4:abcdef0123456789");
    await useSession.getState().clearSession();
    expect(await AsyncStorage.getItem(memoryCursorKey("https://a.test"))).toBeNull();
  });
});
