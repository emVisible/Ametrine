import { describe, expect, it } from "vitest";
import { diffBuildNotification, type BuildNotificationState } from "./buildNotifications";

const state = (
  overrides: Partial<BuildNotificationState> = {},
): BuildNotificationState => ({
  sessionId: "s1",
  status: "running",
  pendingIds: [],
  ...overrides,
});

describe("build notification transitions", () => {
  it("does not notify on initial load", () => {
    expect(diffBuildNotification(null, state({ status: "waiting", pendingIds: ["p1"] }))).toBeNull();
  });

  it("notifies when a new approval/question becomes pending", () => {
    const note = diffBuildNotification(
      state({ status: "running" }),
      state({ status: "waiting", pendingIds: ["p1"] }),
    );
    expect(note?.key).toContain("waiting:s1:p1");
    expect(note?.title).toContain("需要你处理");
  });

  it("notifies on completion and failure/interruption", () => {
    const done = diffBuildNotification(
      state({ status: "running" }),
      state({ status: "idle" }),
    );
    expect(done?.key).toContain("done:s1");
    expect(done?.title).toContain("完成");

    const failed = diffBuildNotification(
      state({ status: "running" }),
      state({ status: "failed", error: "boom" }),
    );
    expect(failed?.title).toContain("失败");
    expect(failed?.body).toBe("boom");

    const interrupted = diffBuildNotification(
      state({ status: "running" }),
      state({ status: "interrupted" }),
    );
    expect(interrupted?.title).toContain("中断");

    expect(
      diffBuildNotification(state({ status: "idle" }), state({ status: "idle" })),
    ).toBeNull();
  });

  it("does not notify if only pending ids disappear (answer handled in another tab)", () => {
    expect(
      diffBuildNotification(
        state({ status: "waiting", pendingIds: ["p1"] }),
        state({ status: "running", pendingIds: [] }),
      ),
    ).toBeNull();
  });
});
