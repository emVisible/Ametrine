// src/utils/buildContext.test.ts
import { describe, expect, it } from "vitest";
import type { BuildEvent } from "../api/build";
import {
  contextRefKey,
  contextRefLabel,
  formatContextTokens,
  latestContextUsage,
  slashCommandOf,
} from "./buildContext";

function event(type: string, data: Record<string, unknown>): BuildEvent {
  return {
    seq: 1,
    type,
    run_id: null,
    created_at: "2026-12-16T00:00:00Z",
    data,
  };
}

describe("build context utils", () => {
  it("reads latest assistant usage and subtracts compaction shadowed tokens", () => {
    const events = [
      event("assistant/message", {
        usage: { inputTokens: 4000, outputTokens: 100 },
      }),
      event("compaction/summary", { shadowedTokenCount: 1500 }),
    ];
    const usage = latestContextUsage(events, "model-a", 32000);
    expect(usage).toEqual({
      used: 2500,
      window: 32000,
      model: "model-a",
      percent: 8,
    });
    expect(latestContextUsage([event("status", {})], "model-a", 32000)).toBeNull();
  });

  it("recognizes only native slash commands", () => {
    expect(slashCommandOf("/compact")).toBe("/compact");
    expect(slashCommandOf("/compact extra")).toBeNull();
    expect(slashCommandOf("/plan")).toBe("/plan");
    expect(slashCommandOf("/plan focus on tests")).toBe("/plan focus on tests");
    expect(slashCommandOf("/goal ship M3")).toBe("/goal ship M3");
    expect(slashCommandOf("/unknown")).toBeNull();
    expect(slashCommandOf("hello /goal")).toBeNull();
  });

  it("formats references and token counts", () => {
    expect(
      contextRefKey({
        type: "kb_collection",
        database_name: "kb",
        collection_name: "docs",
      }),
    ).toBe("kb_collection:kb/docs");
    expect(
      contextRefLabel({
        type: "kb_document",
        document_id: "d1",
        title: "guide.md",
      }),
    ).toBe("guide.md");
    expect(formatContextTokens(950)).toBe("950");
    expect(formatContextTokens(9500)).toBe("9.5k");
    expect(formatContextTokens(128000)).toBe("128k");
  });
});
