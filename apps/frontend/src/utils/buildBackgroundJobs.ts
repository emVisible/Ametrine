// src/utils/buildBackgroundJobs.ts
// 从 dsh 的 job/registered、job/settled 事件重建后台任务面板。
import type { BuildEvent } from "../api/build";

export interface BackgroundJobSummary {
  id: string;
  kind: string;
  label: string;
  status: string;
  detail?: string;
  owner?: string;
  startedAt?: number | string;
  finishedAt?: number | string;
}

export function summarizeBackgroundJobs(events: BuildEvent[]): BackgroundJobSummary[] {
  const jobs = new Map<string, BackgroundJobSummary>();
  for (const event of events) {
    if (event.type !== "job/registered" && event.type !== "job/settled") continue;
    const data = event.data || {};
    const rawId = data.jobId ?? data.job_id;
    if (typeof rawId !== "string" || !rawId) continue;
    const existing = jobs.get(rawId);
    if (event.type === "job/registered") {
      jobs.set(rawId, {
        id: rawId,
        kind: typeof data.kind === "string" ? data.kind : existing?.kind || "job",
        label:
          typeof data.label === "string"
            ? data.label
            : existing?.label || rawId,
        status: "running",
        owner: typeof data.owner === "string" ? data.owner : existing?.owner,
        startedAt:
          (data.startedAt as number | string | undefined) ?? existing?.startedAt,
      });
    } else {
      const status = typeof data.status === "string" ? data.status : "completed";
      const detail = typeof data.detail === "string" ? data.detail : existing?.detail;
      jobs.set(rawId, {
        id: rawId,
        kind: typeof data.kind === "string" ? data.kind : existing?.kind || "job",
        label:
          typeof data.label === "string"
            ? data.label
            : existing?.label || rawId,
        status,
        ...(detail ? { detail } : {}),
        owner: typeof data.owner === "string" ? data.owner : existing?.owner,
        startedAt:
          (data.startedAt as number | string | undefined) ?? existing?.startedAt,
        finishedAt:
          (data.finishedAt as number | string | undefined) ?? existing?.finishedAt,
      });
    }
  }
  return [...jobs.values()].sort((a, b) => {
    const aRunning = a.status === "running" || a.status === "stopping";
    const bRunning = b.status === "running" || b.status === "stopping";
    if (aRunning !== bRunning) return aRunning ? -1 : 1;
    return String(b.startedAt ?? "").localeCompare(String(a.startedAt ?? ""));
  });
}

export function isBackgroundJobRunning(job: BackgroundJobSummary): boolean {
  return job.status === "running" || job.status === "stopping";
}
