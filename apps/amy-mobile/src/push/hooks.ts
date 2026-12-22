import * as Notifications from "expo-notifications";
import { type Href, useRouter } from "expo-router";
import { useCallback, useEffect, useRef } from "react";
import { routeFromNotificationResponse } from ".";

/** 通知点击/冷启动 → App 路由；同一通知只处理一次。 */
export function useNotificationNavigation(): void {
  const router = useRouter();
  const handled = useRef<Set<string>>(new Set());
  const navigate = useCallback(
    (response: Notifications.NotificationResponse | null | undefined) => {
      if (!response) return;
      const id = response.notification.request.identifier;
      if (handled.current.has(id)) return;
      handled.current.add(id);
      const route = routeFromNotificationResponse(response);
      if (route) router.push(route as Href);
    },
    [router],
  );
  useEffect(() => {
    const subscription =
      Notifications.addNotificationResponseReceivedListener(navigate);
    Notifications.getLastNotificationResponseAsync()
      .then((response) => navigate(response))
      .catch(() => {});
    return () => subscription.remove();
  }, [navigate]);
}
