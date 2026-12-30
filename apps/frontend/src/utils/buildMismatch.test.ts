import { describe, expect, it } from "vitest";
import { isBuildMismatch } from "./buildMismatch";

describe("isBuildMismatch", () => {
  it("相同或缺失指纹不误报", () => {
    expect(isBuildMismatch("rev:1:2", "rev:1:2")).toBe(false);
    expect(isBuildMismatch("", "rev:1:2")).toBe(false);
    expect(isBuildMismatch("rev:1:2", null)).toBe(false);
  });

  it("不同指纹（旧后端/旧前端）会报警", () => {
    expect(isBuildMismatch("rev2:2:2", "rev1:1:2")).toBe(true);
    expect(isBuildMismatch(" rev2 ", "rev1")).toBe(true);
  });
});
