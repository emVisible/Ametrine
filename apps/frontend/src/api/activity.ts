import { apiClient } from "./client";

export interface ActivityItem {
  id: number;
  kind: string;
  actor: string;
  summary: string;
  conversation_id: string | null;
  session_id: string | null;
  ref_id: string | null;
  payload: Record<string, unknown>;
  occurred_at: string;
}

export interface ActivityToday {
  date: string;
  counts: Record<string, number>;
  total: number;
  items: ActivityItem[];
}

export const activityAPI = {
  list: (limit = 50) =>
    apiClient<ActivityItem[]>(`/activity?limit=${limit}`),
  today: () => apiClient<ActivityToday>("/activity/today"),
  summary: (days = 7) =>
    apiClient<{ days: number; counts: Record<string, number> }>(
      `/activity/summary?days=${days}`,
    ),
};
