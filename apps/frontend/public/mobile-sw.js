/*
 * Ametrine 移动收件箱 Service Worker。
 * 只处理安装/激活、推送显示与通知点击；不拦截 fetch、不缓存 HTML/JS（离线不提供假壳）。
 * 载荷只含通用标题、路由 id/URL 与 tag，正文由页面打开后通过受限 API 拉取。
 */
self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (err) {
    data = {};
  }
  const title =
    typeof data.title === "string" && data.title ? data.title : "Ametrine";
  const target =
    typeof data.url === "string" && data.url.startsWith("/m") ? data.url : "/m";
  const options = {
    body: "",
    icon: "/icons/icon-192.png",
    badge: "/icons/icon-192.png",
    data: { url: target },
  };
  if (typeof data.tag === "string" && data.tag) options.tag = data.tag;
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const rawUrl =
    typeof data.url === "string" && data.url.startsWith("/m") ? data.url : "/m";
  const target = new URL(rawUrl, self.location.origin).href;
  event.waitUntil(
    (async () => {
      const all = await self.clients.matchAll({
        type: "window",
        includeUncontrolled: true,
      });
      const mobile = all.find((client) => {
        try {
          const url = new URL(client.url);
          return (
            url.origin === self.location.origin &&
            (url.pathname === "/m" || url.pathname.startsWith("/m/"))
          );
        } catch (err) {
          return false;
        }
      });
      if (mobile) {
        try {
          await mobile.focus();
        } catch (err) {
          /* 聚焦失败仍可导航 */
        }
        if (typeof mobile.navigate === "function") {
          try {
            await mobile.navigate(target);
            return;
          } catch (err) {
            /* 回退到打开新窗口 */
          }
        }
        if (mobile.url === target) return;
      }
      await self.clients.openWindow(target);
    })(),
  );
});
