import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { translate } from "../i18n";
import { I18nCtx } from "../i18n/context";
import { OverviewTabs } from "./OverviewTabs";

function render(active: "overview" | "workbench") {
  return renderToStaticMarkup(
    <MemoryRouter
      initialEntries={[active === "workbench" ? "/dashboard/workbench" : "/dashboard"]}
    >
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (key, vars) => translate("zh-CN", key, vars),
        }}
      >
        <OverviewTabs active={active} />
      </I18nCtx.Provider>
    </MemoryRouter>,
  );
}

describe("OverviewTabs", () => {
  it("renders overview and workbench tabs with the active section selected", () => {
    const overview = render("overview");
    expect(overview).toContain("概览");
    expect(overview).toContain("工作台");
    expect(overview).toMatch(/aria-selected="true"[^>]*>概览/);
    expect(overview).toMatch(/aria-selected="false"[^>]*>工作台/);

    const workbench = render("workbench");
    expect(workbench).toMatch(/aria-selected="false"[^>]*>概览/);
    expect(workbench).toMatch(/aria-selected="true"[^>]*>工作台/);
  });
});
