import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { E2eeVaultPanel } from "./E2eeVaultPanel";

describe("E2eeVaultPanel", () => {
  it("renders E2EE vault title and setup actions before initialization", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(["personal", "e2ee", "devices"], { items: [], total: 0 });
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <I18nCtx.Provider
          value={{
            lang: "zh-CN",
            setLang: () => {},
            t: (path, vars) => translate("zh-CN", path, vars),
          }}
        >
          <E2eeVaultPanel />
        </I18nCtx.Provider>
      </QueryClientProvider>,
    );
    expect(html).toContain("端到端加密记忆保险库");
    expect(html).toContain("未初始化");
    expect(html).toContain("启用 E2EE 保险库（新保险库）");
    expect(html).toContain("加入已有保险库（新设备）");
  });
});
