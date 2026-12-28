import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { BuildPermissionEditor } from "./BuildPermissionEditor";

function wrap(node: React.ReactNode) {
  return renderToStaticMarkup(
    <I18nCtx.Provider
      value={{
        lang: "zh-CN",
        setLang: () => {},
        t: (key, vars) => translate("zh-CN", key, vars),
      }}
    >
      {node}
    </I18nCtx.Provider>,
  );
}

describe("BuildPermissionEditor", () => {
  it("offers only native dsh permission presets and host-credential hint", () => {
    const html = wrap(
      <BuildPermissionEditor value={{ permission: "workspace-write" }} onChange={() => {}} />,
    );
    expect(html).toContain("只读");
    expect(html).toContain("工作区可写");
    expect(html).toContain("完全访问（本机终端）");
    expect(html).toContain("dsh 原生");
    expect(html).toContain("SSH");
    expect(html).not.toContain("Personal Access Token");
    expect(html).not.toContain("Git 凭据");
  });
});
