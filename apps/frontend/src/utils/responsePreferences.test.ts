import { describe, expect, it } from "vitest";
import {
  compactResponsePreferences,
  EMPTY_RESPONSE_PREFERENCES,
  EXTRA_MAX_CHARS,
  readResponsePreferences,
} from "./responsePreferences";

describe("responsePreferences", () => {
  it("reads structured response preferences", () => {
    expect(
      readResponsePreferences({
        preferences: {
          response: {
            language: "zh",
            length: "concise",
            format: "bullets",
            clarify: "ask",
            extra: "解释概念时多举例",
          },
        },
        system_prompt: "旧提示词不应优先",
      }),
    ).toEqual({
      language: "zh",
      length: "concise",
      format: "bullets",
      clarify: "ask",
      extra: "解释概念时多举例",
    });
  });

  it("drops unknown enum values and falls back to legacy prompt as extra", () => {
    const prefs = readResponsePreferences({
      preferences: { response: { language: "fr", length: "weird" } },
      system_prompt: "请先给结论，再解释原因",
    });
    expect(prefs.language).toBe("");
    expect(prefs.length).toBe("");
    expect(prefs.extra).toBe("请先给结论，再解释原因");
  });

  it("truncates legacy and extra text to the cap", () => {
    const long = "a".repeat(EXTRA_MAX_CHARS + 20);
    expect(
      readResponsePreferences({ preferences: null, system_prompt: long }).extra,
    ).toHaveLength(EXTRA_MAX_CHARS);
    expect(
      readResponsePreferences({ preferences: { response: { extra: long } }, system_prompt: null })
        .extra,
    ).toHaveLength(EXTRA_MAX_CHARS);
  });

  it("compacts empty fields and trims extra", () => {
    expect(
      compactResponsePreferences({
        ...EMPTY_RESPONSE_PREFERENCES,
        length: "detailed",
        extra: "  少用比喻  ",
      }),
    ).toEqual({ length: "detailed", extra: "少用比喻" });
    expect(compactResponsePreferences({ ...EMPTY_RESPONSE_PREFERENCES })).toEqual({});
  });
});
