import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { MemoryHome } from "./MemoryHome";

function wrap(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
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

describe("MemoryHome", () => {
  it("renders digest, pending candidates, conflicts, all items, manual add and maintenance sections", () => {
    const html = wrap(<MemoryHome />);
    expect(html).toContain("陪伴角色");
    expect(html).toContain("关系与核心摘要");
    expect(html).toContain("关系时间线");
    expect(html).toContain("待确认候选");
    expect(html).toContain("冲突待裁决");
    expect(html).toContain("全部记忆");
    expect(html).toContain("手动记一条");
    expect(html).toContain("自动维护");
    expect(html).toContain("立即整理");
    expect(html).toContain("后台任务");
    expect(html).toContain("数据与迁移");
    expect(html).toContain("导出记忆 JSON");
    expect(html).toContain("搜索记忆正文");
    expect(html).toContain("xl:grid-cols-[minmax(0,1fr)_22rem]");
    expect(html).toContain("sm:grid-cols-2 xl:grid-cols-3");
  });
});
