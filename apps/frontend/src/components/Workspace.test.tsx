import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import type { BuildWorkspace } from "../api/build";
import { I18nCtx } from "../i18n/context";
import { translate } from "../i18n";
import { WorkspaceContext, type WorkspaceContextValue } from "../workspace/useWorkspace";
import { WorkspaceSwitcher } from "./WorkspaceSwitcher";
import { FolderPickerButton, FolderBrowserBody } from "./build/FolderPickerButton";
import { shouldFallbackToFolderBrowser } from "../utils/folderPicker";
import { ApiError } from "../api/client";
import { basenameOfPath, filterWorkspaces } from "../utils/workspace";

function wrap(node: React.ReactNode, client: QueryClient) {
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <I18nCtx.Provider
          value={{
            lang: "zh-CN",
            setLang: () => {},
            t: (path, vars) => translate("zh-CN", path, vars),
          }}
        >
          {node}
        </I18nCtx.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function workspace(overrides: Partial<BuildWorkspace>): BuildWorkspace {
  return {
    id: "w1",
    name: "Ametrine",
    path: "/repo/ametrine",
    root_path: "/repo/ametrine",
    slug: "ametrine",
    status: "active",
    capabilities: { permission: "workspace-write" },
    access: "owner",
    can_write: true,
    can_manage: true,
    can_delete: true,
    created_at: "",
    updated_at: "",
    ...overrides,
  };
}

function ctx(overrides: Partial<WorkspaceContextValue>): WorkspaceContextValue {
  return {
    workspaces: [],
    allWorkspaces: [],
    activeWorkspace: null,
    activeWorkspaceId: null,
    setActiveWorkspaceId: () => {},
    loading: false,
    error: null,
    refresh: () => {},
    switcherOpen: true,
    setSwitcherOpen: () => {},
    requestOpenSwitcher: () => {},
    manageRequest: 0,
    requestManageWorkspace: () => {},
    projectStateRequest: 0,
    requestProjectState: () => {},
    ...overrides,
  };
}

describe("workspace helpers", () => {
  it("filters by name or path and extracts folder names", () => {
    const rows = [
      workspace({ id: "a", name: "Alpha", root_path: "/repo/alpha" }),
      workspace({ id: "b", name: "Beta", root_path: "/repo/beta" }),
    ];
    expect(filterWorkspaces(rows, "alp").map((r) => r.id)).toEqual(["a"]);
    expect(filterWorkspaces(rows, "/repo/beta").map((r) => r.id)).toEqual(["b"]);
    expect(filterWorkspaces(rows, " ").length).toBe(2);
    expect(basenameOfPath("/Users/me/Notes/")).toBe("Notes");
    expect(basenameOfPath("C:\\repo\\app")).toBe("app");
  });
});

describe("WorkspaceSwitcher", () => {
  it("renders compact popover with search, paths, readonly hint and folder creation", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const shared = workspace({
      id: "w2",
      name: "团队仓库",
      root_path: "/shared/team",
      shared: true,
      access: "read",
      can_write: false,
      can_manage: false,
    });
    const own = workspace({});
    const html = wrap(
      <WorkspaceContext.Provider
        value={ctx({
          workspaces: [own, shared],
          allWorkspaces: [own, shared],
          activeWorkspace: shared,
          activeWorkspaceId: "w2",
        })}
      >
        <WorkspaceSwitcher onOpenProjectState={() => {}} onManage={() => {}} />
      </WorkspaceContext.Provider>,
      client,
    );
    expect(html).toContain("团队仓库");
    expect(html).toContain("切换工作区");
    expect(html).toContain("按名称或路径搜索工作区");
    expect(html).toContain("Ametrine");
    expect(html).toContain("/repo/ametrine");
    expect(html).toContain("/shared/team");
    expect(html).toContain("共享");
    expect(html).toContain("只读共享工作区可查看与切换");
    expect(html).toContain("选择文件夹…");
    expect(html).toContain("新建空白工作区");
    expect(html).not.toContain("管理当前工作区");
    expect(html).toContain("项目状态");
    // 不再提供手填路径的输入框（搜索框仅按名称/路径过滤，不接受路径输入）
    expect(html).not.toMatch(/placeholder="[^"]*(~\/|\/Users|\/repo|\/shared)/);
    expect(html).toContain('placeholder="留空则使用文件夹名"');
  });

  it("only renders manage as an in-place action when onManage is provided", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const own = workspace({});
    const withoutHandler = wrap(
      <WorkspaceContext.Provider
        value={ctx({
          workspaces: [own],
          allWorkspaces: [own],
          activeWorkspace: own,
          activeWorkspaceId: "w1",
        })}
      >
        <WorkspaceSwitcher onOpenProjectState={() => {}} />
      </WorkspaceContext.Provider>,
      client,
    );
    expect(withoutHandler).not.toContain("管理当前工作区");
    expect(withoutHandler).not.toContain("/build?workspace=");

    const withHandler = wrap(
      <WorkspaceContext.Provider
        value={ctx({
          workspaces: [own],
          allWorkspaces: [own],
          activeWorkspace: own,
          activeWorkspaceId: "w1",
        })}
      >
        <WorkspaceSwitcher onManage={() => {}} />
      </WorkspaceContext.Provider>,
      client,
    );
    expect(withHandler).toContain("管理当前工作区");
    expect(withHandler).not.toContain("/build?workspace=");
  });

  it("shows empty state and always offers folder picker", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const html = wrap(
      <WorkspaceContext.Provider value={ctx({})}>
        <WorkspaceSwitcher />
      </WorkspaceContext.Provider>,
      client,
    );
    expect(html).toContain("还没有工作区");
    expect(html).toContain("未选择工作区");
    expect(html).toContain("选择文件夹…");
  });
});

describe("FolderPicker fallback", () => {
  it("renders no manual path input and lists allowed-root directories", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["build", "folder-browse", "user", ""], {
      path: "",
      parent: null,
      entries: [
        { name: "projects", path: "/allowed/projects" },
        { name: "notes", path: "/allowed/notes" },
      ],
      roots: ["/allowed"],
      truncated: false,
    });
    const html = wrap(
      <FolderBrowserBody scope="user" onSelect={() => {}} />,
      client,
    );
    expect(html).toContain("允许根目录");
    expect(html).toContain("projects");
    expect(html).toContain("notes");
    expect(html).toContain("进入第一个允许根");
    expect(html).toContain("选择当前文件夹");
    expect(html).not.toContain("<input");
  });

  it("falls back to directory browser only on HTTP 501", () => {
    expect(shouldFallbackToFolderBrowser(new ApiError(501, "unavailable"))).toBe(true);
    expect(shouldFallbackToFolderBrowser(new ApiError(422, "无法打开目录浏览器"))).toBe(false);
    expect(shouldFallbackToFolderBrowser(new ApiError(500, "unavailable"))).toBe(false);
    expect(shouldFallbackToFolderBrowser(new Error("无法打开"))).toBe(false);
  });

  it("offers both native picker and directory browser entry", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const html = wrap(
      <FolderPickerButton onPick={() => {}} />,
      client,
    );
    expect(html).toContain("选择文件夹…");
    expect(html).toContain("使用目录浏览器");
    expect(html).not.toContain("<input");
  });
});
