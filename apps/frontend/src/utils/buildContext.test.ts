// src/utils/buildContext.test.ts
import { describe, expect, it } from "vitest";
import type { BuildEvent } from "../api/build";
import {
  candidateRefs,
  contextRefKey,
  contextRefLabel,
  contextRefSecondary,
  formatContextTokens,
  latestContextUsage,
  mergeContextRef,
  pruneRootContextRefs,
  removeContextRef,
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

  it("counts dsh cached prompt tokens in context usage", () => {
    const events = [
      event("assistant/message", {
        usage: {
          inputTokens: 508,
          outputTokens: 175,
          cacheReadTokens: 895744,
          totalTokens: 896427,
        },
      }),
    ];
    const usage = latestContextUsage(events, "deepseek-v4.1-flash", 1_000_000);
    expect(usage).toEqual({
      used: 896252,
      window: 1_000_000,
      model: "deepseek-v4.1-flash",
      percent: 90,
    });
  });

  it("adds Anthropic snake cache fields to input tokens", () => {
    const events = [
      event("assistant/message", {
        usage: {
          input_tokens: 9,
          output_tokens: 1,
          cache_read_input_tokens: 300,
          cache_creation_input_tokens: 20,
        },
      }),
    ];
    const usage = latestContextUsage(events, "claude", 1000);
    expect(usage).toEqual({
      used: 329,
      window: 1000,
      model: "claude",
      percent: 33,
    });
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

  it("labels, keys, dedupes and prunes local reference folders", () => {
    const file = {
      type: "local_file",
      root_id: "r1",
      path: "notes/plan.md",
      label: "本地文件 docs/notes/plan.md",
    };
    const dir = {
      type: "local_dir",
      root_id: "r1",
      path: "",
      label: "本地文件夹 docs",
    };
    expect(contextRefLabel(file)).toBe("本地文件 docs/notes/plan.md");
    expect(contextRefLabel({ type: "local_file", path: "a.md" })).toBe("本地文件 a.md");
    expect(contextRefLabel({ type: "local_dir" })).toBe("本地文件夹");
    expect(contextRefKey(file)).toBe("local_file:r1:notes/plan.md");
    expect(contextRefKey(dir)).toBe("local_dir:r1:");

    const merged = mergeContextRef([file], { ...file, label: "changed" });
    expect(merged).toHaveLength(1);
    expect(merged[0]?.label).toBe("本地文件 docs/notes/plan.md");
    const added = mergeContextRef(merged, {
      type: "kb_document",
      document_id: "d1",
      title: "guide.md",
    });
    expect(added).toHaveLength(2);

    const mixed = [
      file,
      dir,
      { type: "local_file", root_id: "r2", path: "other.md", label: "其他" },
      { type: "kb_document", document_id: "d1", title: "guide.md" },
    ];
    const pruned = pruneRootContextRefs(mixed, "r1");
    expect(pruned.map(contextRefKey)).toEqual([
      "local_file:r2:other.md",
      "kb_document:d1",
    ]);
    expect(pruneRootContextRefs(mixed, "")).toBe(mixed);
  });

  it("maps reference candidates with descriptions and exposes secondary labels", () => {
    const refs = candidateRefs({
      databases: [
        { type: "kb_database", name: "kb", description: "产品文档", label: "kb" },
      ],
      collections: [
        {
          type: "kb_collection",
          database_name: "kb",
          collection_name: "docs",
          description: "接口文档",
          label: "kb/docs",
        },
      ],
      documents: [
        {
          type: "kb_document",
          document_id: "d1",
          title: "guide.md",
          database_name: "kb",
          collection_name: "docs",
          label: "guide.md",
        },
      ],
      artifacts: [
        {
          type: "build_artifact",
          artifact_id: "a1",
          path: "out/report.md",
          title: "Report",
          session_id: "s1",
          label: "out/report.md",
        },
      ],
    });
    expect(refs.map(contextRefKey)).toEqual([
      "kb_database:kb",
      "kb_collection:kb/docs",
      "kb_document:d1",
      "build_artifact:a1",
    ]);
    expect(contextRefSecondary(refs[0]!)).toBe("产品文档");
    expect(contextRefSecondary(refs[2]!)).toBe("kb/docs");
    expect(contextRefSecondary(refs[3]!)).toBe("out/report.md");
    expect(candidateRefs(undefined)).toEqual([]);
  });

  it("keys personal quotes by event id, labels excerpts and removes them by key", () => {
    const memory = {
      type: "personal_quote",
      event_id: "ev-000007",
      label: "回答先给结论再解释",
    };
    expect(contextRefKey(memory)).toBe("personal_quote:ev-000007");
    expect(contextRefKey({ ...memory, label: "另一个摘要" })).toBe("personal_quote:ev-000007");
    expect(contextRefLabel(memory)).toBe("回答先给结论再解释");
    expect(contextRefLabel({ type: "personal_quote", event_id: "ev-000008" })).toBe(
      "个人原话 ev-000008",
    );
    expect(contextRefLabel({ type: "personal_quote" })).toBe("个人原话");
    expect(
      removeContextRef(
        [memory, { type: "kb_document", document_id: "d1", title: "guide.md" }],
        { ...memory, label: "changed label" },
      ).map(contextRefKey),
    ).toEqual(["kb_document:d1"]);
  });

  it("keys memory items by memory id and keeps their label", () => {
    const memory = {
      type: "memory_item",
      memory_id: "mem-000011",
      label: "偏好先给结论",
    };
    expect(contextRefKey(memory)).toBe("memory_item:mem-000011");
    expect(contextRefKey({ ...memory, label: "changed" })).toBe("memory_item:mem-000011");
    expect(contextRefLabel(memory)).toBe("偏好先给结论");
    expect(contextRefLabel({ type: "memory_item", memory_id: "mem-000012" })).toBe(
      "记忆 mem-000012",
    );
    expect(contextRefLabel({ type: "memory_item" })).toBe("记忆");
  });
});
