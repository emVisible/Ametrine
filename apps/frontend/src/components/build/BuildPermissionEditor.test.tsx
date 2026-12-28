import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { ConfirmContext } from "../../hooks/useConfirm";
import { ToastContext } from "../../hooks/useToast";
import { BuildPermissionEditor } from "./BuildPermissionEditor";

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
          t: (key, vars) => translate("zh-CN", key, vars),
        }}
      >
        <ToastContext.Provider value={{ toast: () => {} }}>
          <ConfirmContext.Provider value={async () => true}>
            {node}
          </ConfirmContext.Provider>
        </ToastContext.Provider>
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

describe("BuildPermissionEditor", () => {
  it("shows one-click presets and GitHub connection up front", () => {
    const html = wrap(
      <BuildPermissionEditor
        value={{
          mode: "off",
          hostsText: "",
          extraRootsText: "",
          write: true,
          gitEnabled: false,
          gitScopesText: "repo",
        }}
        onChange={() => {}}
      />,
    );
    expect(html).toContain("离线开发");
    expect(html).toContain("标准联网");
    expect(html).toContain("完全联网");
    expect(html).toContain("自定义");
    expect(html).toContain("GitHub 连接");
    expect(html).toContain("保存凭据");
    expect(html).toContain("高级设置");
  });
});
