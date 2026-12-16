import { describe, expect, it } from "vitest";
import type { BuildModelOption } from "../api/build";
import {
  buildEffortOptions,
  buildModelMetaLabel,
  buildModelOptionLabel,
  formatBuildBindingParams,
  parseBuildBindingParams,
  selectedBuildModel,
} from "./buildModels";

const model = (overrides: Partial<BuildModelOption>): BuildModelOption => ({
  id: "model-a",
  provider_id: 1,
  provider_name: "Provider A",
  provider_kind: "openai_compatible",
  is_primary: true,
  degraded: false,
  degraded_reason: "",
  metadata: {
    context_window: 200000,
    max_tokens: 8192,
    vision: true,
    reasoning: true,
    native_tools: true,
  },
  ...overrides,
});

describe("selectedBuildModel", () => {
  it("keeps the session model when it is still a candidate", () => {
    const models = [
      model({ id: "primary" }),
      model({ id: "fallback", is_primary: false }),
    ];
    expect(selectedBuildModel("fallback", models)).toBe("fallback");
  });

  it("falls back to the primary / first candidate when the session model is stale", () => {
    const models = [
      model({ id: "fallback", is_primary: false }),
      model({ id: "primary" }),
    ];
    expect(selectedBuildModel("gone", models)).toBe("primary");
    expect(selectedBuildModel(undefined, [model({ id: "fallback", is_primary: false })])).toBe(
      "fallback",
    );
    expect(selectedBuildModel(undefined, [])).toBe("");
  });
});

describe("buildEffortOptions", () => {
  it("always includes the default (empty) option", () => {
    expect(buildEffortOptions(["minimal", "high"])).toEqual([
      "",
      "minimal",
      "high",
    ]);
    expect(buildEffortOptions(undefined)).toEqual([
      "",
      "minimal",
      "low",
      "medium",
      "high",
    ]);
  });
});

describe("model metadata labels", () => {
  it("shows context/max tokens and capability flags", () => {
    expect(
      buildModelMetaLabel({
        context_window: 200000,
        max_tokens: 16000,
        vision: false,
        reasoning: true,
      }),
    ).toBe("200000 ctx · 16000 out · reasoning");
    expect(buildModelMetaLabel(undefined)).toBe("—");
  });

  it("marks degraded models in the option label", () => {
    expect(
      buildModelOptionLabel(
        model({
          id: "glm-5.3",
          provider_name: "OpenCode Go",
          degraded: true,
        }),
      ),
    ).toContain("degraded");
  });
});

describe("build binding params", () => {
  it("round-trips params JSON and rejects non-objects", () => {
    expect(formatBuildBindingParams(undefined)).toBe("");
    const text = formatBuildBindingParams({
      context_window: 200000,
      fallback: ["gpt-4.1-mini"],
    });
    expect(parseBuildBindingParams(text)).toEqual({
      ok: true,
      value: { context_window: 200000, fallback: ["gpt-4.1-mini"] },
    });
    expect(parseBuildBindingParams("")).toEqual({ ok: true, value: {} });
    expect(parseBuildBindingParams("{")).toEqual({
      ok: false,
      code: "invalidJson",
    });
    expect(parseBuildBindingParams("[1]")).toEqual({
      ok: false,
      code: "notObject",
    });
  });
});
