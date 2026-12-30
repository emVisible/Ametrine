// 页面与工作区布局契约：宽度、padding、顶栏高度、对话列与滚动边界只在这里定义。
// 页面根只选择布局族（pageFrame）；局部元素（弹层/下拉/截断文本）仍可保留自己的宽度。

export type PageWidth = "standard" | "wide" | "reading" | "narrow";

/** 顶级页面四种布局族的宽度；具体页面不再手写 max-w。 */
export const PAGE_WIDTHS: Record<PageWidth, string> = {
  standard: "max-w-[68rem]",
  wide: "max-w-[80rem]",
  reading: "max-w-[64rem]",
  narrow: "max-w-[48rem]",
};

/** 顶级页面统一水平/垂直留白。 */
export const PAGE_PADDING = "px-4 py-6 md:px-8";

export function pageFrame(
  width: PageWidth = "standard",
  options: { fill?: boolean } = {},
): string {
  const base = `mx-auto w-full ${PAGE_WIDTHS[width]} ${PAGE_PADDING}`;
  // 填充页：占满 AppLayout main 剩余高度，自己划定 pane 滚动边界，不产生页面级滚动。
  return options.fill ? `${base} flex h-full min-h-0 flex-col overflow-hidden` : base;
}

/** 兼容旧导入：默认 standard 页面容器。 */
export const PAGE_CONTAINER = pageFrame("standard");

/** 页面内纵向 stack 的统一 gap。 */
export const PAGE_STACK = "flex flex-col gap-4";

/** 顶栏/品牌栏共享高度，桌面与移动一致。 */
export const APP_BAR = "h-12";

/** 工作区顶部栏（Build 等）：与侧栏品牌栏同高同节拍。 */
export const WORKBENCH_TOP_BAR =
  "flex h-12 shrink-0 items-center gap-2 border-b border-line-subtle bg-surface px-4 md:px-5";

/** 对话工作区唯一列宽：Amy 与 Build 的 header/消息/错误/Composer 共用。 */
export const CHAT_COLUMN = "mx-auto w-full max-w-[60rem] px-4 md:px-6";

/** 填充页内部每个独立滚动面板的契约 class。 */
export const PANE_SCROLL = "min-h-0 flex-1 overflow-y-auto overscroll-contain";
