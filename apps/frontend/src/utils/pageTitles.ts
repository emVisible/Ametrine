// src/utils/pageTitles.ts
// 标签页标题跟着路由走：多标签 browsing 时用户要能认出哪个是知识库、哪个是 Amy 或会话。
// 这里只负责「路径 → 文案键」，翻译由调用方用当前语言的 t() 完成。
import type { MsgKey } from "../i18n";

export const APP_NAME = "Ametrine";

/** 按路径段匹配，否则 "/amys" 会被当成 "/amy" 的子页。 */
function under(path: string, prefix: string) {
  return path === prefix || path.startsWith(`${prefix}/`);
}

const TITLES: { match: (path: string) => boolean; key: MsgKey }[] = [
  // 工作台是概览板块的二级路由；排在 /dashboard 之前，标签页才会显示「工作台」而不是「概览」。
  { match: (p) => under(p, "/dashboard/workbench"), key: "page.workbench" },
  { match: (p) => under(p, "/dashboard"), key: "page.dashboard" },
  { match: (p) => under(p, "/amy/house"), key: "page.house" },
  { match: (p) => under(p, "/amy/day"), key: "page.day" },
  { match: (p) => under(p, "/amy/archive"), key: "page.archive" },
  { match: (p) => under(p, "/amy"), key: "page.amy" },
  // 旧「个人」链接仍保留标题映射（路由会重定向到 /amy）
  { match: (p) => under(p, "/personal/house"), key: "page.house" },
  { match: (p) => under(p, "/personal/day"), key: "page.day" },
  { match: (p) => under(p, "/personal/archive"), key: "page.archive" },
  { match: (p) => under(p, "/personal"), key: "page.personal" },
  { match: (p) => under(p, "/build"), key: "page.build" },
  // 回答质量队列已并入知识库板块的二级路由；必须排在 /admin/vector 之前才不会被认成知识库页。
  { match: (p) => under(p, "/admin/vector/quality"), key: "page.queue" },
  { match: (p) => under(p, "/admin/vector"), key: "page.vector" },
  { match: (p) => under(p, "/admin/access"), key: "page.access" },
  // 旧的 /admin/queue 只做重定向，保留标题映射兼容旧书签。
  { match: (p) => under(p, "/admin/queue"), key: "page.queue" },
  { match: (p) => under(p, "/admin/personal"), key: "page.personalAdmin" },
  { match: (p) => under(p, "/admin/inference"), key: "page.inference" },
  // 租户子页面用租户名以外的通用标题：这里拿不到租户名（数据在页面里加载），
  // 编一个 id 进标题反而不如稳定的「租户详情」。
  { match: (p) => under(p, "/admin/tenants"), key: "page.tenantDetail" },
  { match: (p) => under(p, "/settings"), key: "page.settings" },
  { match: (p) => under(p, "/profile"), key: "page.profile" },
  { match: (p) => under(p, "/403"), key: "page.forbidden" },
];

/** 返回文案键（如 "page.amy"）而不是成品文字：调用方可能是组件外，也可能是测试。 */
export function pageTitleForPath(pathname: string): MsgKey | null {
  return TITLES.find((t) => t.match(pathname))?.key ?? null;
}

/**
 * 传入**已经翻译好**的界面文字（或 null）。
 * 不在这里读模块级 currentLang：Provider 写那个值用的是 effect，而子组件的 effect
 * 先于父组件跑，切语言的那一次 commit 里这里拿到的还是旧语言 —— 实测标题会慢一拍。
 */
export function applyDocumentTitle(label: string | null) {
  document.title = label ? `${label} · ${APP_NAME}` : APP_NAME;
}
