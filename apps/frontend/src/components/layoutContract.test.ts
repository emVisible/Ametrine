/**
 * 布局契约回归：页面根容器、对话列、填充页高度与响应式顶栏不能退回散落写法。
 * 与 disclosure.test.ts 一样用源码扫描钉住结构约束（SSR 之外的布局类约束）。
 */
import { describe, expect, it } from "vitest";

const sources = import.meta.glob("../**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

function source(name: string): string {
  const base = name.split("/").pop() as string;
  const hit = Object.entries(sources).find(
    ([file]) => file === base || file.endsWith(`/${base}`),
  );
  if (!hit) throw new Error(`source not found: ${name}`);
  return hit[1];
}

describe("layout contract", () => {
  it("keeps page roots on layout families instead of ad-hoc widths", () => {
    const forbidden = [
      "max-w-[72rem]",
      "max-w-[64rem]",
      "max-w-[48rem]",
      "max-w-[42rem]",
      "max-w-7xl",
    ];
    for (const page of [
      "pages/Amy.tsx",
      "pages/Profile.tsx",
      "pages/Forbidden.tsx",
      "pages/PersonalHouse.tsx",
      "pages/PersonalDay.tsx",
      "pages/PersonalArchive.tsx",
      "pages/Settings.tsx",
      "pages/Dashboard.tsx",
    ]) {
      const text = source(page);
      for (const bad of forbidden) expect(text, `${page} contains ${bad}`).not.toContain(bad);
    }
    expect(source("pages/Amy.tsx")).toContain('pageFrame("wide", { fill: true })');
    expect(source("pages/Profile.tsx")).toContain('pageFrame("narrow")');
    expect(source("pages/PersonalHouse.tsx")).toContain('pageFrame("reading")');
    expect(source("pages/Forbidden.tsx")).toContain('pageFrame("narrow")');
  });

  it("uses PageHeader for the dashboard header", () => {
    const dashboard = source("pages/Dashboard.tsx");
    expect(dashboard).toContain("<PageHeader");
    expect(dashboard).not.toContain('<header className="mb-5 flex flex-wrap');
  });

  it("aligns Amy thread header, messages, errors and composer to one chat column", () => {
    const thread = source("components/amy/AmyThread.tsx");
    expect(thread).toContain("CHAT_COLUMN");
    expect(thread).not.toContain("max-w-3xl");
    expect(thread).not.toContain("max-w-[60rem]");
    expect(thread).not.toContain("calc(100dvh");
    expect(thread).toContain("PANE_SCROLL");
  });

  it("keeps Build messages and composer on the same shared chat column", () => {
    const chat = source("components/chat.tsx");
    expect(chat).toContain("CHAT_COLUMN");
    expect(chat).not.toContain("STUDIO_COLUMN");
    expect(chat).not.toContain("max-w-[88rem]");
    expect(chat.match(/CHAT_COLUMN/g)?.length ?? 0).toBeGreaterThanOrEqual(2);
  });

  it("moves Amy rail to xl and keeps only pane-level scrolling", () => {
    const workspace = source("components/amy/AmyWorkspace.tsx");
    expect(workspace).toContain("xl:flex-row");
    expect(workspace).not.toContain("lg:flex-row");
    expect(workspace).toContain("xl:w-[19rem]");
    const page = source("pages/Amy.tsx");
    expect(page).toContain('pageFrame("wide", { fill: true })');
    expect(page).not.toContain("lg:overflow-hidden");
  });

  it("reuses shared top bar height in shell and Build, with narrow-screen Build collapse", () => {
    const shell = source("components/AppLayout.tsx");
    expect(shell).toContain("APP_BAR");
    expect(shell).not.toContain("h-11 shrink-0");
    const build = source("pages/Build.tsx");
    expect(build).toContain("WORKBENCH_TOP_BAR");
    expect(build).toContain("md:hidden");
    expect(build).toContain("hidden min-w-0 flex-1 items-center gap-2 md:flex");
  });


  it("keeps workspace switcher popover unclipped and right-aligned near viewport edge", () => {
    const switcher = source("components/WorkspaceSwitcher.tsx");
    expect(switcher).toContain("alignRight");
    expect(switcher).toContain("max-h-[calc(100dvh-4rem)]");
    expect(switcher).toContain("overflow-y-auto");
    expect(switcher).toContain('alignRight ? "right-0" : "left-0"');
    expect(source("components/layout.ts")).not.toContain("flex h-full min-h-0 flex-col overflow-hidden");
  });

  it("keeps the original sidebar order and drawer search entry", () => {
    const nav = source("components/sidebarNav.ts");
    const order = [
      '/dashboard',
      '/admin/vector',
      '/admin/inference',
      '/admin/access',
      '/settings',
    ].map((to) => nav.indexOf(`to: "${to}"`));
    expect(order.every((idx) => idx > -1)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    const shell = source("components/AppLayout.tsx");
    expect(shell).toContain("onOpenPalette={() => {");
  });
});
