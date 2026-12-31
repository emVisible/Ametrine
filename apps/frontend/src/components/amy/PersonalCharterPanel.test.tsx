import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { PersonalCharterPanel } from "./PersonalCharterPanel";

function wrap(client: QueryClient) {
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (path, vars) => translate("zh-CN", path, vars),
        }}
      >
        <PersonalCharterPanel />
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

describe("PersonalCharterPanel", () => {
  it("shows an honest empty state and creation action when no charter exists", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(["personal", "charter"], { charter: null, versions: [] });
    const html = wrap(client);
    expect(html).toContain("未设置");
    expect(html).toContain("写个人宪章");
    expect(html).toContain("还没有个人宪章");
    expect(html).toContain("个人宪章不能覆盖 SOUL");
  });

  it("shows current charter content, revision, hash and version history", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(["personal", "charter"], {
      charter: {
        revision: 2,
        sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
        note: "补充边界",
        is_active: true,
        created_by: 1,
        created_at: "2026-12-29T10:00:00+00:00",
        content: "我的目标：做可验证的个人系统。\n边界：默认不外发。",
        policy: {
          delegation_enabled: true,
          allowed_scopes: ["build:context"],
          max_delegation_ttl_seconds: 600,
          max_active_delegations_per_agent: 3,
          require_delegation_reason: true,
        },
      },
      versions: [
        {
          revision: 2,
          sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
          note: "补充边界",
          is_active: true,
          created_by: 1,
          created_at: "2026-12-29T10:00:00+00:00",
        },
        {
          revision: 1,
          sha256: "1111111111111111111111111111111111111111111111111111111111111111",
          note: "初版",
          is_active: false,
          created_by: 1,
          created_at: "2026-12-28T10:00:00+00:00",
        },
      ],
    });
    const html = wrap(client);
    expect(html).toContain("r2");
    expect(html).toContain("abcdef123456");
    expect(html).toContain("我的目标：做可验证的个人系统。");
    expect(html).toContain("编辑宪章");
    expect(html).toContain("版本历史");
    expect(html).toContain("补充边界");
    expect(html).toContain("初版");
    expect(html).toContain("当前生效");
    expect(html).toContain("委托政策");
    expect(html).toContain("代理委托：允许");
    expect(html).toContain("build:context");
    expect(html).toContain("600s");
    expect(html).toContain("必填用途");
  });
});
