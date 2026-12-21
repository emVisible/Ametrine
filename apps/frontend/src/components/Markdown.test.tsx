import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import Markdown, { type MarkdownFileLinks } from "./Markdown";
import { I18nCtx } from "../i18n/context";
import type { MsgKey } from "../i18n";
import { resolveWorkspaceFileLink } from "../utils/buildFiles";

function renderMarkdown(content: string, fileLinks?: MarkdownFileLinks) {
  return renderToStaticMarkup(
    <I18nCtx.Provider
      value={{ lang: "zh-CN", setLang: () => {}, t: (key: MsgKey) => String(key) }}
    >
      <Markdown content={content} fileLinks={fileLinks} />
    </I18nCtx.Provider>,
  );
}

describe("Markdown file links", () => {
  const root = "/Users/thawn/.ametrine/build/workspaces/u1/default";
  const fileLinks: MarkdownFileLinks = {
    resolve: (href) => resolveWorkspaceFileLink(root, href),
    open: () => {},
  };

  it("renders workspace file links for in-page opening instead of a new tab", () => {
    const html = renderMarkdown(
      `成稿在 [article.md](<${root}/article.md>)。`,
      fileLinks,
    );
    expect(html).toContain(`href="${root}/article.md"`);
    expect(html).not.toContain('target="_blank"');
  });

  it("keeps external links opening in a new tab", () => {
    const html = renderMarkdown("[site](https://example.com/article.md)", fileLinks);
    expect(html).toContain('target="_blank"');
    expect(html).toContain('rel="noopener noreferrer"');
  });
});
