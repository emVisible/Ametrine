import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { CompanionManager } from "./CompanionManager";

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

describe("CompanionManager", () => {
  it("shows a compact create trigger without rendering the heavy form inline", () => {
    const html = wrap(<CompanionManager />);
    expect(html).toContain("陪伴角色");
    expect(html).toContain("新建角色");
    expect(html).not.toContain("新角色名字");
    expect(html).not.toContain("角色设定（可选，低权威）");
  });
});
