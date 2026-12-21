import { describe, expect, it } from "vitest";
import {
  attentionKindKey,
  attentionOptions,
  controlActionKey,
  defaultDeviceName,
  formatCountdown,
  formatLocalTime,
  isMobileControlAction,
  reportStateKeyFor,
  stageKeyFor,
} from "./helpers";

describe("mobile helpers", () => {
  it("derives a friendly default device name", () => {
    expect(defaultDeviceName("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)")).toBe("iPhone");
    expect(defaultDeviceName("Mozilla/5.0 (iPad; CPU OS 18_0)")).toBe("iPad");
    expect(defaultDeviceName("Mozilla/5.0 (Linux; Android 15)")).toBe("Android");
    expect(defaultDeviceName("Mozilla/5.0 (Macintosh)")).toBe("");
    expect(defaultDeviceName(undefined)).toBe("");
  });

  it("formats pairing countdown with zero floor", () => {
    const now = Date.parse("2026-12-21T10:00:00Z");
    expect(formatCountdown("2026-12-21T10:09:59Z", now)).toBe("09:59");
    expect(formatCountdown("2026-12-21T10:09:59Z", now + 599_000)).toBe("00:00");
    expect(formatCountdown("2026-12-21T10:05:00Z", now)).toBe("05:00");
    expect(formatCountdown("invalid", now)).toBe("00:00");
    expect(formatCountdown(null, now)).toBe("00:00");
  });

  it("normalizes attention options from strings and objects", () => {
    expect(
      attentionOptions({
        options: [
          "允许",
          3,
          { value: "a", label: "方案 A" },
          { id: "b", label: "方案 B" },
          { value: null },
          null,
        ],
      }),
    ).toEqual([
      { value: "允许", label: "允许" },
      { value: "3", label: "3" },
      { value: "a", label: "方案 A" },
      { value: "b", label: "方案 B" },
    ]);
  });

  it("maps kinds/actions/stages/reports to existing i18n keys", () => {
    expect(attentionKindKey("approval")).toBe("mobile.kindApproval");
    expect(attentionKindKey("unknown")).toBe("mobile.kindGeneric");
    expect(controlActionKey("steer")).toBe("mobile.actionSteer");
    expect(controlActionKey("other")).toBe("mobile.kindGeneric");
    expect(stageKeyFor("review_ready")).toBe("amy.stageReviewReady");
    expect(reportStateKeyFor("ready")).toBe("amy.reportReady");
    expect(reportStateKeyFor("nope")).toBeNull();
    expect(isMobileControlAction("done")).toBe(true);
    expect(isMobileControlAction("answer")).toBe(false);
  });

  it("returns empty local time for invalid timestamps", () => {
    expect(formatLocalTime("not-a-date")).toBe("");
    expect(formatLocalTime(null)).toBe("");
    expect(formatLocalTime("2026-12-21T10:00:00Z")).not.toBe("");
  });
});
