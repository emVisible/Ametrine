import { describe, expect, it } from "vitest";
import type { BuildEvent } from "../api/build";
import {
  eventText,
  isProcessEvent,
  summarizeProcessEvents,
} from "./buildTranscript";

function ev(type: string, data: Record<string, unknown> = {}, seq = 1): BuildEvent {
  return { seq, type, data, run_id: null, created_at: "2026-12-22T00:00:00Z" };
}

describe("buildTranscript", () => {
  it("extracts text from direct text and message content blocks", () => {
    expect(eventText(ev("assistant/message", { text: "hello" }))).toBe("hello");
    expect(
      eventText(
        ev("tool/result", {
          message: { content: [{ text: "a" }, { type: "x" }, { text: "b" }] },
        }),
      ),
    ).toBe("ab");
  });

  it("classifies tool and compaction events as process, leaves dialogue alone", () => {
    expect(isProcessEvent(ev("tool/call"))).toBe(true);
    expect(isProcessEvent(ev("tool/result"))).toBe(true);
    expect(isProcessEvent(ev("compaction/summary"))).toBe(true);
    expect(isProcessEvent(ev("assistant/message"))).toBe(false);
    expect(isProcessEvent(ev("ametrine/prompt"))).toBe(false);
    expect(isProcessEvent(ev("ametrine/error"))).toBe(false);
  });

  it("summarizes counts, non-empty results and latest tool name", () => {
    const summary = summarizeProcessEvents([
      ev("tool/call", { name: "read" }, 1),
      ev("tool/result", { text: "" }, 2),
      ev("tool/call", { name: "bash" }, 3),
      ev("tool/result", { text: "total 0" }, 4),
      ev("tool/result", { text: "ok" }, 5),
    ]);
    expect(summary).toEqual({
      toolCalls: 2,
      toolResults: 2,
      latestTool: "bash",
    });
  });
});
