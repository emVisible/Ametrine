import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { translate } from "../i18n";
import { I18nCtx } from "../i18n/context";
import { KnowledgeTabs } from "./KnowledgeTabs";

function render(active: "vector" | "queue") {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[active === "queue" ? "/admin/vector/quality" : "/admin/vector"]}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (key, vars) => translate("zh-CN", key, vars),
        }}
      >
        <KnowledgeTabs active={active} />
      </I18nCtx.Provider>
    </MemoryRouter>,
  );
}

describe("KnowledgeTabs", () => {
  it("renders both tabs with the active section selected", () => {
    const vector = render("vector");
    expect(vector).toContain("知识库");
    expect(vector).toContain("回答质量");
    expect(vector).toMatch(/aria-selected="true"[^>]*>知识库/);
    expect(vector).toMatch(/aria-selected="false"[^>]*>回答质量/);

    const queue = render("queue");
    expect(queue).toMatch(/aria-selected="false"[^>]*>知识库/);
    expect(queue).toMatch(/aria-selected="true"[^>]*>回答质量/);
  });
});
