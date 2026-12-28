import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { MemoryHome } from "./MemoryHome";

function wrap(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return renderToStaticMarkup(
    <MemoryRouter>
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
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

describe("MemoryHome", () => {
  it("keeps a lean memory workspace: toolbar, views and digest only", () => {
    const html = wrap(<MemoryHome />);
    expect(html).toContain("记一条");
    expect(html).toContain("角色与设置");
    expect(html).toContain("全部记忆");
    expect(html).toContain("待审阅");
    expect(html).toContain("时间线");
    expect(html).toContain("关系与核心摘要");
    expect(html).toContain("搜索记忆正文");
    expect(html).toContain("xl:grid-cols-[minmax(0,1fr)_20rem]");
  });

  it("does not keep low-frequency management, maintenance or migration panels in memory", () => {
    const html = wrap(<MemoryHome />);
    expect(html).not.toContain("新建角色");
    expect(html).not.toContain("新角色名字");
    expect(html).not.toContain("自动维护");
    expect(html).not.toContain("后台任务");
    expect(html).not.toContain("数据与迁移");
  });

  it("does not render the add form inline before opening the modal", () => {
    const html = wrap(<MemoryHome />);
    expect(html).not.toContain("记一句稳定的偏好、约定或重要事实…");
  });
});
