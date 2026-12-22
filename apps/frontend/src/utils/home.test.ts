import { describe, expect, it } from "vitest";
import { homePathFor, isPersonalTenant } from "./home";

describe("homePathFor", () => {
  it("个人租户默认进入 Amy 统一入口", () => {
    expect(homePathFor({ tenant_mode: "personal" })).toBe("/amy");
  });

  it("知识库租户与未加载用户落在概览", () => {
    expect(homePathFor({ tenant_mode: "knowledge" })).toBe("/dashboard");
    expect(homePathFor(null)).toBe("/dashboard");
    expect(homePathFor(undefined)).toBe("/dashboard");
  });
});

describe("isPersonalTenant", () => {
  it("只有 personal 租户开启概览工作台入口", () => {
    expect(isPersonalTenant({ tenant_mode: "personal" })).toBe(true);
    expect(isPersonalTenant({ tenant_mode: "knowledge" })).toBe(false);
    expect(isPersonalTenant(null)).toBe(false);
    expect(isPersonalTenant(undefined)).toBe(false);
  });
});
