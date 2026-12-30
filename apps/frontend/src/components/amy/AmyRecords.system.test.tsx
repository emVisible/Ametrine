import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { AmyRecords } from "./AmyRecords";

function wrap(node: React.ReactNode, route = "/amy?tab=system") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[route]}>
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

describe("AmyRecords system layout", () => {
  it("groups system into persona, memory and account sections", () => {
    const html = wrap(<AmyRecords tab="system" />);
    expect(html).toContain("偏好与人格");
    expect(html).toContain("记忆与角色");
    expect(html).toContain("账户与审计");
    expect(html).toContain("回答偏好");
    expect(html).toContain("Amy 的原则");
    expect(html).toContain("代理与委托");
  });

  it("places companions, maintenance, jobs, migration and legacy ledger in the memory section", () => {
    const html = wrap(
      <AmyRecords tab="system" />,
      "/amy?tab=system&section=memory",
    );
    expect(html).toContain("陪伴角色");
    expect(html).toContain("新建角色");
    expect(html).toContain("自动维护");
    expect(html).toContain("后台任务");
    expect(html).toContain("数据与迁移");
    expect(html).toContain("原话账本与检索（旧版）");
    expect(html).not.toContain("只影响 Amy 的表达与默认做法");
  });

  it("keeps quota, personal settings and audit in the account section", () => {
    const html = wrap(
      <AmyRecords tab="system" />,
      "/amy?tab=system&section=account",
    );
    expect(html).toContain("用量配额");
    expect(html).toContain("个人设置");
    expect(html).toContain("审计与操作留痕");
    expect(html).not.toContain("每个陪伴有自己的关系记忆空间");
  });
});
