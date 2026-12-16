import { describe, expect, it } from "vitest";
import type { BuildEvent } from "../api/build";
import {
  latestWindow,
  mergeEvents,
  newestSeq,
  olderWindow,
  oldestSeq,
} from "./buildEvents";

function event(seq: number, text = `event-${seq}`): BuildEvent {
  return {
    seq,
    type: seq % 2 === 0 ? "assistant/message" : "ametrine/prompt",
    data: { text },
    run_id: null,
    created_at: `2026-12-15T00:00:${String(seq % 60).padStart(2, "0")}Z`,
  };
}

describe("build event pagination", () => {
  it("loads the latest window of a 1200-event session and pages older events without gaps", () => {
    const all = Array.from({ length: 1200 }, (_, index) => event(index + 1));
    let loaded = latestWindow(all, 100);

    expect(loaded).toHaveLength(100);
    expect(oldestSeq(loaded)).toBe(1101);
    expect(newestSeq(loaded)).toBe(1200);
    expect(loaded[loaded.length - 1]?.data.text).toBe("event-1200");

    let before = 1101;
    let guard = 0;
    let hasMore = true;
    while (hasMore && guard < 20) {
      const page = olderWindow(all, before, 100);
      loaded = mergeEvents(loaded, page.events);
      hasMore = page.hasMore;
      before = oldestSeq(loaded)!;
      guard += 1;
    }

    expect(loaded).toHaveLength(1200);
    expect(loaded[0]?.seq).toBe(1);
    expect(loaded[loaded.length - 1]?.seq).toBe(1200);
    expect(loaded.map((item) => item.seq)).toEqual(all.map((item) => item.seq));
  });

  it("dedupes overlapping / incremental windows and keeps the final reply after live clears", () => {
    const first = latestWindow(
      Array.from({ length: 1200 }, (_, index) => event(index + 1)),
      100,
    );
    const tail = [event(1200, "final reply"), event(1201, "after-final")];
    const merged = mergeEvents(first, tail);
    expect(merged).toHaveLength(101);
    expect(merged[merged.length - 2]?.data.text).toBe("final reply");
    expect(merged[merged.length - 1]?.seq).toBe(1201);
    // 重复合并同一批增量不改变结果
    expect(mergeEvents(merged, tail)).toEqual(merged);
  });
});
