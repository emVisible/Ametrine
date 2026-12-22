import { describe, expect, it } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import type { BuildFileContent } from "../../api/build";
import { translate } from "../../i18n";
import { I18nCtx } from "../../i18n/context";
import { FilePreview } from "./FilePreview";

function renderPreview(
  path: string,
  content: Partial<BuildFileContent>,
  props: { rootPath?: string } = {},
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const data: BuildFileContent = {
    path,
    size: content.content?.length ?? 0,
    binary: false,
    truncated: false,
    content: "",
    ...content,
  };
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (key, vars) => translate("zh-CN", key, vars),
        }}
      >
        <FilePreview workspaceId="w1" path={path} content={data} {...props} />
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

describe("FilePreview", () => {
  it("renders Markdown by default with a rendered/raw toggle", () => {
    const html = renderPreview("EVIDENCE.md", {
      content: "# 证据账本\n\n**重点**\n\n| 列 | 值 |\n| --- | --- |\n| a | 1 |\n",
    });
    expect(html).toContain("<h1>证据账本</h1>");
    expect(html).toContain("<strong>重点</strong>");
    expect(html).toContain("<table");
    expect(html).not.toContain("# 证据账本");
    expect(html).toContain('role="tablist"');
    expect(html).toContain("渲染");
    expect(html).toContain("原文");
    expect(html).toContain('aria-selected="true"');
    expect(html).toContain("在 Finder 中显示");
  });

  it("renders CSV as a table and keeps raw parsing out of the default view", () => {
    const html = renderPreview("scores.csv", {
      content: "name,score\nAda,10\nBob,12\n",
    });
    expect(html).toContain("<table");
    expect(html).toContain("<th>name</th>");
    expect(html).toContain("<td");
    expect(html).toContain("Ada");
    expect(html).not.toContain("name,score");
  });

  it("renders HTML inside a script-less sandboxed iframe", () => {
    const html = renderPreview("report.html", {
      content: "<h1>Hello</h1>",
    });
    expect(html).toContain("<iframe");
    expect(html).toContain('sandbox=""');
    expect(html.toLowerCase()).toContain("srcdoc");
    expect(html).toContain("已禁用脚本");
  });

  it("pretty-prints JSON and falls back to raw text with a notice when invalid", () => {
    const valid = renderPreview("events.json", { content: '{"a":1}' });
    expect(valid).toContain("渲染");
    expect(valid).not.toContain('{"a":1}');

    const invalid = renderPreview("broken.json", { content: "{oops}" });
    expect(invalid).toContain("JSON 解析失败");
    expect(invalid).toContain("{oops}");
  });

  it("offers highlighting for code and only a plain view for text/binary", () => {
    const code = renderPreview("app.py", {
      content: 'print("hi")\n',
    });
    expect(code).toContain("渲染");
    expect(code).toContain("原文");
    expect(code).toContain("print");

    const text = renderPreview("notes.txt", { content: "plain note\n" });
    expect(text).toContain("plain note");
    expect(text).not.toContain(">渲染<");

    const binary = renderPreview("data.bin", { binary: true, content: null });
    expect(binary).toContain("二进制文件无法在此预览");
    expect(binary).toContain("在 Finder 中显示");
  });

  it("shows truncation notice only alongside readable text", () => {
    const html = renderPreview("big.md", {
      content: "# Big\n",
      truncated: true,
      size: 1024 * 1024,
    });
    expect(html).toContain("仅显示前 512 KB");
  });
});
