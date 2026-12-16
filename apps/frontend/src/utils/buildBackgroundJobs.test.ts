import { describe, expect, it } from "vitest";
import type { BuildEvent } from "../api/build";
import {
  isBackgroundJobRunning,
  summarizeBackgroundJobs,
} from "./buildBackgroundJobs";

function jobEvent(seq: number, type: string, data: Record<string, unknown>): BuildEvent {
  return {
    seq,
    type,
    data,
    run_id: null,
    created_at: "2026-12-15T00:00:00Z",
  };
}

describe("background jobs from dsh session events", () => {
  it("reconstructs running and settled jobs", () => {
    const events = [
      jobEvent(1, "job/registered", {
        jobId: "bash-1",
        owner: "owner-1",
        kind: "bash",
        label: "sleep 60",
        startedAt: 100,
      }),
      jobEvent(2, "job/registered", {
        jobId: "bash-2",
        owner: "owner-1",
        kind: "bash",
        label: "npm test",
        startedAt: 200,
      }),
      jobEvent(3, "job/settled", {
        jobId: "bash-2",
        owner: "owner-1",
        kind: "bash",
        label: "npm test",
        status: "completed",
        finishedAt: 300,
        detail: "exit 0",
      }),
    ];

    const jobs = summarizeBackgroundJobs(events);
    expect(jobs).toHaveLength(2);
    const first = jobs.find((job) => job.id === "bash-1")!;
    const second = jobs.find((job) => job.id === "bash-2")!;
    expect(isBackgroundJobRunning(first)).toBe(true);
    expect(first.label).toBe("sleep 60");
    expect(second.status).toBe("completed");
    expect(second.detail).toBe("exit 0");
    expect(isBackgroundJobRunning(second)).toBe(false);
    // 运行中的排在前面，便于 UI 显示可清理项
    expect(jobs[0]?.id).toBe("bash-1");
  });
});
