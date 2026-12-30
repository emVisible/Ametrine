import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { InstancePortabilityPanel } from "./InstancePortabilityPanel";

function wrap() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (path, vars) => translate("zh-CN", path, vars),
        }}
      >
        <InstancePortabilityPanel />
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

describe("InstancePortabilityPanel", () => {
  it("renders bundle export, file picker, preview and confirm controls", () => {
    const html = wrap();
    expect(html).toContain("下载实例包");
    expect(html).toContain("从实例包恢复");
    expect(html).toContain("仅能导入到空实例");
    expect(html).toContain("选择实例包 JSON");
    expect(html).toContain("预检实例包");
    expect(html).toContain("确认导入");
    expect(html).toContain("恢复空实例");
    expect(html).toContain("合并到现有实例");
    // Preview/confirm stay disabled until a valid bundle is checked.
    expect(html).toMatch(/<button[^>]*disabled[^>]*>预检实例包<\/button>/);
    expect(html).toMatch(/<button[^>]*disabled[^>]*>确认导入<\/button>/);
  });
});
