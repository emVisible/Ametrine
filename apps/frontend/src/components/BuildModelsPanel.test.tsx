import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { BuildModelsPanel } from "./BuildModelsPanel";
import { I18nCtx } from "../i18n/context";
import { translate } from "../i18n";
import type { BuildCatalogResponse } from "../api/inference";

const fixture = vi.hoisted(() => ({
  data: null as BuildCatalogResponse | null,
}));

vi.mock("../hooks/queries", () => ({
  useBuildCatalog: () => ({
    data: fixture.data,
    isPending: false,
    error: null,
    refetch: vi.fn(),
  }),
  useSaveBuildCatalog: () => ({ mutate: vi.fn(), isPending: false }),
}));

function renderPanel(data: BuildCatalogResponse) {
  fixture.data = data;
  return renderToStaticMarkup(
    <I18nCtx.Provider
      value={{
        lang: "zh-CN",
        setLang: () => {},
        t: (key, vars) => translate("zh-CN", key, vars),
      }}
    >
      <BuildModelsPanel mode="remote" providers={[]} runningModels={[]} />
    </I18nCtx.Provider>,
  );
}

const catalog: BuildCatalogResponse = {
  bound: true,
  degraded: true,
  degraded_reason: "",
  default_model: "glm-5.4",
  efforts: ["", "minimal", "low", "medium", "high"],
  metadata: {
    context_window: 1000000,
    max_tokens: 131072,
    vision: false,
    reasoning: true,
    native_tools: true,
  },
  models: [
    {
      id: "glm-5.4",
      model: "glm-5.4",
      name: "GLM 5.4",
      provider_id: 23,
      provider_name: "OpenCode Go",
      provider_kind: "opencode_go",
      is_primary: true,
      degraded: true,
      degraded_reason: "",
      metadata: {
        context_window: 1000000,
        max_tokens: 131072,
        vision: false,
        reasoning: true,
        native_tools: true,
      },
      variants: [
        { id: "high", reasoning_effort: "high" },
        { id: "max", reasoning_effort: "max", body: { service_tier: "flex" } },
      ],
      default_variant: "max",
    },
    {
      id: "hy4",
      model: "hy4",
      name: "HY4",
      provider_id: 23,
      provider_name: "OpenCode Go",
      provider_kind: "opencode_go",
      is_primary: false,
      degraded: true,
      degraded_reason: "",
      metadata: {
        context_window: 1048576,
        max_tokens: 65536,
        vision: false,
        reasoning: true,
        native_tools: true,
      },
      variants: [],
      default_variant: "",
    },
  ],
};

describe("BuildModelsPanel", () => {
  it("renders available models, default model and configured variants", () => {
    const html = renderPanel(catalog);
    expect(html).toContain("Build 可用模型与默认模型");
    expect(html).toContain("GLM 5.4");
    expect(html).toContain("HY4");
    expect(html).toContain("默认");
    expect(html).toContain("变体（variant）");
    expect(html).toContain("max · max · {…}");
    expect(html).toContain("添加变体");
    expect(html).toContain("保存可用模型");
  });

  it("explains empty state when no models are configured", () => {
    const html = renderPanel({
      ...catalog,
      bound: false,
      default_model: "",
      models: [],
    });
    expect(html).toContain("还没有可用的 Build 模型");
  });
});
