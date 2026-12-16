// src/utils/buildEvents.ts
// Build 事件分页/增量合并的纯逻辑：按 seq 去重升序，保留已加载的旧事件。
import type { BuildEvent } from "../api/build";

export function mergeEvents(
  existing: BuildEvent[],
  incoming: BuildEvent[],
): BuildEvent[] {
  if (incoming.length === 0) return existing;
  const bySeq = new Map<number, BuildEvent>();
  for (const event of existing) bySeq.set(event.seq, event);
  for (const event of incoming) {
    const current = bySeq.get(event.seq);
    if (!current || !current.created_at || event.created_at >= current.created_at) {
      bySeq.set(event.seq, event);
    }
  }
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

export function oldestSeq(events: BuildEvent[]): number | null {
  return events.length ? (events[0]?.seq ?? null) : null;
}

export function newestSeq(events: BuildEvent[]): number | null {
  return events.length ? (events[events.length - 1]?.seq ?? null) : null;
}

export function latestWindow(events: BuildEvent[], limit = 100): BuildEvent[] {
  return events.length > limit ? events.slice(events.length - limit) : events.slice();
}

export function olderWindow(
  events: BuildEvent[],
  beforeSeq: number,
  limit = 100,
): { events: BuildEvent[]; hasMore: boolean } {
  const eligible = events.filter((event) => event.seq < beforeSeq);
  if (eligible.length <= limit) return { events: eligible, hasMore: false };
  return {
    events: eligible.slice(eligible.length - limit),
    hasMore: true,
  };
}
