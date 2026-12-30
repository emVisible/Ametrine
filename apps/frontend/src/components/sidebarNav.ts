import type { MsgKey } from "../i18n";
import {
  ChatIcon,
  GaugeIcon,
  LayersIcon,
  LibraryIcon,
  SettingsIcon,
  ShieldIcon,
} from "./icons";

export interface NavEntry {
  to: string;
  /** 存文案键而不是文案：切语言时不必重建这张表 */
  labelKey: MsgKey;
  Icon: typeof ChatIcon;
  adminOnly?: boolean;
  /** NavLink 默认对后代路径也判 active，叶子路由必须 end，否则 /admin 会在 /admin/xxx 上同时高亮 */
  exact?: boolean;
}

// 侧栏顺序保持既有导航：概览 → 知识库 → 模型推理(admin) → 组织与权限(admin) → 系统设置。
export const SIDEBAR_NAV: NavEntry[] = [
  // 概览同时承载 /dashboard/workbench，不能 end，否则工作台子视图下侧栏高亮会消失。
  { to: "/dashboard", labelKey: "page.dashboard", Icon: GaugeIcon },
  { to: "/admin/vector", labelKey: "page.vector", Icon: LibraryIcon },
  // 回答质量队列已并入知识库板块：/admin/vector/quality 是它的二级路由，
  // 所以顶级菜单只保留「知识库」一项，NavLink 前缀匹配会让它在两条路由上保持高亮。
  // 模型推理排在知识库之后：它决定「答得好不好」的上限，但不是每天都进的地方
  {
    to: "/admin/inference",
    labelKey: "page.inference",
    Icon: LayersIcon,
    exact: true,
    adminOnly: true,
  },
  { to: "/admin/access", labelKey: "page.access", Icon: ShieldIcon, exact: true, adminOnly: true },
  { to: "/settings", labelKey: "page.settings", Icon: SettingsIcon, exact: true },
];

export function visibleSidebarNav(isAdmin: boolean): NavEntry[] {
  return SIDEBAR_NAV.filter((entry) => !entry.adminOnly || isAdmin);
}
