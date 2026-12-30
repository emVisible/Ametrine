import type { MsgKey } from "../i18n";
import {
  ChatIcon,
  GaugeIcon,
  LayersIcon,
  LibraryIcon,
  SettingsIcon,
  ShieldIcon,
} from "./icons";

interface NavEntry {
  to: string;
  /** 存文案键而不是文案：切语言时不必重建这张表 */
  labelKey: MsgKey;
  Icon: typeof ChatIcon;
  adminOnly?: boolean;
  /** NavLink 默认对后代路径也判 active，叶子路由必须 end，否则 /admin 会在 /admin/xxx 上同时高亮 */
  exact?: boolean;
}

export interface NavGroup {
  key: "workspace" | "management" | "system";
  labelKey: MsgKey;
  items: NavEntry[];
}

// 侧栏分组：工作区高频入口（概览 + Amy/Build 个人区）在前，管理其次，系统设置独立分隔。
export const SIDEBAR_NAV_GROUPS: NavGroup[] = [
  {
    key: "workspace",
    labelKey: "nav.groupWorkspace",
    items: [
      // 概览同时承载 /dashboard/workbench，不能 end，否则工作台子视图下侧栏高亮会消失。
      { to: "/dashboard", labelKey: "page.dashboard", Icon: GaugeIcon },
    ],
  },
  {
    key: "management",
    labelKey: "nav.groupManage",
    items: [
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
      {
        to: "/admin/access",
        labelKey: "page.access",
        Icon: ShieldIcon,
        exact: true,
        adminOnly: true,
      },
    ],
  },
  {
    key: "system",
    labelKey: "nav.groupSystem",
    items: [
      { to: "/settings", labelKey: "page.settings", Icon: SettingsIcon, exact: true },
    ],
  },
];

export function visibleSidebarGroups(isAdmin: boolean): NavGroup[] {
  return SIDEBAR_NAV_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter((entry) => !entry.adminOnly || isAdmin),
  })).filter((group) => group.items.length > 0);
}
