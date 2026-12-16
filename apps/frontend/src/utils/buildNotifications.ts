// src/utils/buildNotifications.ts
// 浏览器通知的触发规则：只在等待回答/审批、完成、失败/中断时提醒，首屏不刷通知。
export interface BuildNotificationState {
  sessionId: string;
  status: string;
  pendingIds: string[];
  error?: string | null;
}

export interface BuildNotification {
  key: string;
  title: string;
  body: string;
}

export function diffBuildNotification(
  previous: BuildNotificationState | null,
  next: BuildNotificationState,
): BuildNotification | null {
  if (!previous || previous.sessionId !== next.sessionId) return null;
  const pendingAdded = next.pendingIds.filter(
    (id) => !previous.pendingIds.includes(id),
  );
  if (pendingAdded.length > 0) {
    return {
      key: `waiting:${next.sessionId}:${pendingAdded[0]}`,
      title: "构建需要你处理",
      body: "有审批或提问正在等待你的回答。",
    };
  }
  const wasActive = previous.status === "running" || previous.status === "waiting";
  if (!wasActive) return null;
  if (next.status === "idle") {
    return {
      key: `done:${next.sessionId}:${next.pendingIds.length}`,
      title: "构建已完成",
      body: "本轮构建运行已经结束。",
    };
  }
  if (next.status === "failed" || next.status === "interrupted") {
    return {
      key: `${next.status}:${next.sessionId}`,
      title: next.status === "interrupted" ? "构建运行中断" : "构建运行失败",
      body: next.error || (next.status === "interrupted" ? "打开页面可继续运行。" : "打开页面查看详情。"),
    };
  }
  return null;
}

export function browserNotificationPermission(): NotificationPermission | "unsupported" {
  if (typeof window === "undefined" || !("Notification" in window)) return "unsupported";
  return Notification.permission;
}

export function showBrowserNotification(notification: BuildNotification): boolean {
  if (browserNotificationPermission() !== "granted") return false;
  try {
    new Notification(notification.title, {
      body: notification.body,
      tag: notification.key,
    });
    return true;
  } catch {
    return false;
  }
}
