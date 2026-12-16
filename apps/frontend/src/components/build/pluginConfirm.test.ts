import { describe, expect, it, vi } from "vitest";
import { confirmPluginAction } from "./pluginConfirm";

describe("confirmPluginAction", () => {
  it("取消时只弹确认框、不发起请求", async () => {
    const confirm = vi.fn(async () => false);
    const run = vi.fn();
    const ok = await confirmPluginAction(
      confirm, { title: "安装", tone: "danger" }, run,
    );
    expect(ok).toBe(false);
    expect(confirm).toHaveBeenCalledOnce();
    expect(run).not.toHaveBeenCalled();
  });

  it("确认后才执行", async () => {
    const confirm = vi.fn(async () => true);
    const run = vi.fn();
    const ok = await confirmPluginAction(
      confirm, { title: "安装", tone: "danger" }, run,
    );
    expect(ok).toBe(true);
    expect(run).toHaveBeenCalledOnce();
  });
});
