import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type {
  BuildContextRef,
  LocalEntries,
  LocalRootsResponse,
} from "../../api/build";
import { translate } from "../../i18n";
import { I18nCtx } from "../../i18n/context";
import { LocalRefsPicker } from "./LocalRefsPicker";
import { localBreadcrumbs } from "../../utils/buildContext";

function wrap(node: React.ReactNode, client: QueryClient) {
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (path, vars) => translate("zh-CN", path, vars),
        }}
      >
        {node}
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

const rootRef: BuildContextRef = {
  type: "local_dir",
  root_id: "r1",
  path: "",
  label: "本地文件夹 notes",
};

const roots: LocalRootsResponse = {
  roots: [
    {
      id: "r1",
      name: "notes",
      path: "/Users/test/notes",
      created_at: "2026-12-21T00:00:00Z",
      ref: rootRef,
    },
  ],
};

const fileRef: BuildContextRef = {
  type: "local_file",
  root_id: "r1",
  path: "plan.md",
  label: "本地文件 notes/plan.md",
};

const entries: LocalEntries = {
  root_id: "r1",
  path: "",
  current_ref: rootRef,
  truncated: true,
  entries: [
    {
      name: "sub",
      path: "sub",
      kind: "dir",
      size: null,
      mtime: "2026-12-20T10:00:00Z",
      supported: true,
      ref: {
        type: "local_dir",
        root_id: "r1",
        path: "sub",
        label: "本地文件夹 notes/sub",
      },
    },
    {
      name: "plan.md",
      path: "plan.md",
      kind: "file",
      size: 1200,
      mtime: "2026-12-20T10:00:00Z",
      supported: true,
      ref: fileRef,
    },
    {
      name: "photo.png",
      path: "photo.png",
      kind: "file",
      size: 2048,
      mtime: "2026-12-20T10:00:00Z",
      supported: false,
      ref: {
        type: "local_file",
        root_id: "r1",
        path: "photo.png",
        label: "本地文件 notes/photo.png",
      },
    },
  ],
};

describe("LocalRefsPicker", () => {
  it("renders authorized roots, read-only promise, browse entries and selected state", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    client.setQueryData(["build", "local-roots"], roots);
    client.setQueryData(["build", "local-entries", "r1", "", ""], entries);
    const html = wrap(
      <LocalRefsPicker
        contextRefs={[fileRef]}
        onAdd={() => {}}
        onRemoveRootRefs={() => {}}
      />,
      client,
    );
    expect(html).toContain("本地资料夹（只读）");
    expect(html).toContain(
      "只读：只在你引用时读取；不写入、不移动、不索引；移除授权后立即失效。",
    );
    expect(html).toContain("notes");
    expect(html).toContain("/Users/test/notes");
    expect(html).toContain("浏览中");
    expect(html).toContain("移除授权");
    expect(html).toContain("授权只读");
    expect(html).not.toContain("~/Documents/notes 或绝对路径");
    expect(html).toContain("使用目录浏览器");
    expect(html).toContain("引用此文件夹");
    expect(html).toContain("按名称筛选当前文件夹");
    expect(html).toContain("sub");
    expect(html).toContain("plan.md");
    expect(html).toContain("进入");
    expect(html).toContain("已选");
    expect(html).toContain("不支持读取");
    expect(html).toContain("仅显示部分条目");
  });

  it("shows zero-noise empty state before any folder is allowed", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    client.setQueryData(["build", "local-roots"], { roots: [] });
    const html = wrap(
      <LocalRefsPicker contextRefs={[]} onAdd={() => {}} />,
      client,
    );
    expect(html).toContain("还没有授权文件夹");
    expect(html).not.toContain("local-refs-browser");
    expect(html).not.toContain("浏览中");
  });

  it("builds breadcrumb paths from the root name and relative path", () => {
    expect(localBreadcrumbs("notes", "")).toEqual([
      { label: "notes", path: "" },
    ]);
    expect(localBreadcrumbs("notes", "sub/deep")).toEqual([
      { label: "notes", path: "" },
      { label: "sub", path: "sub" },
      { label: "deep", path: "sub/deep" },
    ]);
  });
});
