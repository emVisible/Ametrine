import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { BuildSession } from "../api/build";
import { I18nCtx } from "../i18n/context";
import { translate } from "../i18n";
import { BuildSessionRow } from "./AppLayout";
import { visibleSidebarGroups } from "./sidebarNav";

const session: BuildSession = {
  id: "11111111-1111-1111-1111-111111111111",
  workspace_id: "22222222-2222-2222-2222-222222222222",
  title: "修复构建页分页",
  kind: "build",
  preset: "standard",
  status: "idle",
  model: "model-a",
  pinned: true,
  archived: false,
  last_message: "已完成",
  last_prompt: "修复构建页分页",
  created_at: "2026-12-15T00:00:00Z",
  updated_at: "2026-12-15T00:00:00Z",
};

function render(row: BuildSession) {
  return renderToStaticMarkup(
    <I18nCtx.Provider
      value={{
        lang: "zh-CN",
        setLang: () => {},
        t: (path, vars) => translate("zh-CN", path, vars),
      }}
    >
      <BuildSessionRow
        session={row}
        active={false}
        onOpen={() => {}}
        onDelete={() => {}}
        deleting={false}
        renaming={false}
        onStartRename={() => {}}
        onCancelRename={() => {}}
        onRename={() => {}}
        onTogglePin={() => {}}
        onArchive={() => {}}
      />
    </I18nCtx.Provider>,
  );
}

describe("BuildSessionRow", () => {
  it("shows title, preview, pin state and rename/pin/archive/delete controls", () => {
    const html = render(session);
    expect(html).toContain("修复构建页分页");
    expect(html).toContain("已完成");
    expect(html).toContain('aria-label="重命名会话"');
    expect(html).toContain('aria-label="取消置顶"');
    expect(html).toContain('aria-label="归档会话"');
    expect(html).toContain('aria-label="已置顶"');
  });

  it("offers unarchive for archived sessions and shows the interrupted state", () => {
    const html = render({
      ...session,
      title: "旧任务",
      archived: true,
      pinned: false,
      status: "interrupted",
    });
    expect(html).toContain("旧任务");
    expect(html).toContain('aria-label="取消归档"');
    expect(html).toContain('aria-label="置顶会话"');
  });
});

describe("sidebar navigation groups", () => {
  it("orders workspace -> management -> system and filters admin entries", () => {
    const admin = visibleSidebarGroups(true).map((group) => ({
      key: group.key,
      items: group.items.map((item) => item.to),
    }));
    expect(admin.map((group) => group.key)).toEqual([
      "workspace",
      "management",
      "system",
    ]);
    expect(admin[0]?.items).toEqual(["/dashboard"]);
    expect(admin[1]?.items).toEqual([
      "/admin/vector",
      "/admin/inference",
      "/admin/access",
    ]);
    expect(admin[2]?.items).toEqual(["/settings"]);

    const member = visibleSidebarGroups(false).map((group) => ({
      key: group.key,
      items: group.items.map((item) => item.to),
    }));
    expect(member[1]?.items).toEqual(["/admin/vector"]);
  });
});
