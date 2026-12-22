import { describe, expect, it } from "vitest";
import type { BuildTreeNode } from "../api/build";
import {
  canTogglePreview,
  collectFiles,
  fileDir,
  fileName,
  fileSuffix,
  filterFiles,
  isRenderableImagePath,
  languageForFile,
  parseDelimited,
  prettyJson,
  previewKindFor,
  resolveMarkdownFileTarget,
} from "./filePreview";

describe("filePreview classification", () => {
  it("maps extensions to preview kinds and respects binary", () => {
    expect(previewKindFor("docs/EVIDENCE.md")).toBe("markdown");
    expect(previewKindFor("raw/events.json")).toBe("json");
    expect(previewKindFor("report.html")).toBe("html");
    expect(previewKindFor("chart.svg")).toBe("svg");
    expect(previewKindFor("chart.PNG", true)).toBe("image");
    expect(previewKindFor("paper.pdf", true)).toBe("pdf");
    expect(previewKindFor("data.csv")).toBe("csv");
    expect(previewKindFor("data.tsv")).toBe("csv");
    expect(previewKindFor("src/app.py")).toBe("code");
    expect(previewKindFor("Dockerfile")).toBe("code");
    expect(previewKindFor("notes.txt")).toBe("text");
    expect(previewKindFor(".gitignore")).toBe("text");
    expect(previewKindFor("blob.bin", true)).toBe("binary");
    expect(previewKindFor("broken.md", true)).toBe("binary");
  });

  it("exposes toggle only where rendered and raw both make sense", () => {
    for (const kind of ["markdown", "html", "svg", "json", "csv", "code"] as const) {
      expect(canTogglePreview(kind)).toBe(true);
    }
    for (const kind of ["image", "pdf", "text", "binary"] as const) {
      expect(canTogglePreview(kind)).toBe(false);
    }
  });

  it("maps syntax languages and image suffixes", () => {
    expect(languageForFile("main.py")).toBe("python");
    expect(languageForFile("app.tsx")).toBe("tsx");
    expect(languageForFile("Dockerfile")).toBe("docker");
    expect(languageForFile("Makefile")).toBe("makefile");
    expect(languageForFile("sample.unknown")).toBe("text");
    expect(isRenderableImagePath("a/b.PNG")).toBe(true);
    expect(isRenderableImagePath("a/b.svg")).toBe(true);
    expect(isRenderableImagePath("a/b.pdf")).toBe(false);
  });

  it("splits file names and suffixes consistently", () => {
    expect(fileName("raw/events.json")).toBe("events.json");
    expect(fileDir("raw/events.json")).toBe("raw");
    expect(fileDir("events.json")).toBe("");
    expect(fileSuffix("bundle.TAR.GZ")).toBe("gz");
    expect(fileSuffix(".env")).toBe("");
  });
});

describe("workspace tree file search", () => {
  const tree: BuildTreeNode[] = [
    {
      path: "raw",
      name: "raw",
      kind: "dir",
      children: [
        { path: "raw/events.json", name: "events.json", kind: "file", size: 12 },
        { path: "raw/notes.txt", name: "notes.txt", kind: "file", size: 3 },
      ],
    },
    { path: "EVIDENCE.md", name: "EVIDENCE.md", kind: "file", size: 100 },
  ];

  it("collects only files and filters by relative path", () => {
    expect(collectFiles(tree).map((node) => node.path)).toEqual([
      "raw/events.json",
      "raw/notes.txt",
      "EVIDENCE.md",
    ]);
    expect(filterFiles(tree, "events").map((node) => node.path)).toEqual([
      "raw/events.json",
    ]);
    expect(filterFiles(tree, "RAW/").map((node) => node.path)).toEqual([
      "raw/events.json",
      "raw/notes.txt",
    ]);
    expect(filterFiles(tree, "  ")).toEqual([]);
    expect(filterFiles(tree, "missing")).toEqual([]);
  });
});

describe("resolveMarkdownFileTarget", () => {
  it("resolves relative links against the current file directory", () => {
    expect(resolveMarkdownFileTarget("README.md", "./raw/events.json")).toEqual({
      path: "raw/events.json",
      isDirectory: false,
    });
    expect(resolveMarkdownFileTarget("docs/report.md", "../raw/events.json#top")).toEqual({
      path: "raw/events.json",
      isDirectory: false,
    });
    expect(resolveMarkdownFileTarget("docs/report.md", "./chart.png")).toEqual({
      path: "docs/chart.png",
      isDirectory: false,
    });
    expect(resolveMarkdownFileTarget("README.md", "docs/")).toEqual({
      path: "docs",
      isDirectory: true,
    });
    expect(resolveMarkdownFileTarget("README.md", "my%20file.md")).toEqual({
      path: "my file.md",
      isDirectory: false,
    });
    expect(resolveMarkdownFileTarget("README.md", "dir\\a.md")).toEqual({
      path: "dir/a.md",
      isDirectory: false,
    });
  });

  it("treats rooted links as workspace-relative or strips the workspace root", () => {
    expect(resolveMarkdownFileTarget("README.md", "/raw/events.json")).toEqual({
      path: "raw/events.json",
      isDirectory: false,
    });
    const root = "/Users/a/proj";
    expect(resolveMarkdownFileTarget("docs/report.md", "/Users/a/proj/docs/x.md", root)).toEqual({
      path: "docs/x.md",
      isDirectory: false,
    });
    expect(resolveMarkdownFileTarget("docs/report.md", "file:///Users/a/proj/docs/x.md", root)).toEqual({
      path: "docs/x.md",
      isDirectory: false,
    });
    expect(resolveMarkdownFileTarget("README.md", "/Users/a/proj", root)).toEqual({
      path: "",
      isDirectory: true,
    });
  });

  it("rejects escapes, external URLs and in-page anchors", () => {
    expect(resolveMarkdownFileTarget("README.md", "../secret.txt")).toBeNull();
    expect(resolveMarkdownFileTarget("docs/report.md", "../../secret.txt")).toBeNull();
    expect(resolveMarkdownFileTarget("README.md", "https://example.com/a.md")).toBeNull();
    expect(resolveMarkdownFileTarget("README.md", "mailto:a@example.com")).toBeNull();
    expect(resolveMarkdownFileTarget("README.md", "//cdn.example.com/a.png")).toBeNull();
    expect(resolveMarkdownFileTarget("README.md", "#section")).toBeNull();
    expect(resolveMarkdownFileTarget("README.md", "?x=1")).toBeNull();
    expect(resolveMarkdownFileTarget("README.md", "")).toBeNull();
    expect(resolveMarkdownFileTarget("README.md", null)).toBeNull();
  });
});

describe("parseDelimited", () => {
  it("parses quoted fields, escaped quotes, embedded newlines and CRLF", () => {
    const parsed = parseDelimited(
      '\uFEFFname,note\r\n"Ada, A.","line1\nline2"\r\nBob,"he said ""hi"""\r\n',
    );
    expect(parsed.rows).toEqual([
      ["name", "note"],
      ["Ada, A.", "line1\nline2"],
      ["Bob", 'he said "hi"'],
    ]);
    expect(parsed.truncatedRows).toBe(false);
    expect(parsed.truncatedCols).toBe(false);
  });

  it("supports TSV and ignores trailing newline/blank rows", () => {
    expect(parseDelimited("a\tb\n1\t2\n", "\t").rows).toEqual([
      ["a", "b"],
      ["1", "2"],
    ]);
    expect(parseDelimited("").rows).toEqual([]);
    expect(parseDelimited("a,b\n\n1,2\n").rows).toEqual([
      ["a", "b"],
      ["1", "2"],
    ]);
  });

  it("truncates rows and columns with flags", () => {
    const wide = parseDelimited("a,b,c\n1,2,3\n", ",", 10, 2);
    expect(wide.rows).toEqual([
      ["a", "b"],
      ["1", "2"],
    ]);
    expect(wide.truncatedCols).toBe(true);
    expect(wide.truncatedRows).toBe(false);

    const tall = parseDelimited("a\nb\nc\n", ",", 2, 10);
    expect(tall.rows).toEqual([["a"], ["b"]]);
    expect(tall.truncatedRows).toBe(true);
  });
});

describe("prettyJson", () => {
  it("pretty-prints valid JSON and reports parse errors", () => {
    expect(prettyJson('{"a":1}')).toEqual({
      ok: true,
      text: '{\n  "a": 1\n}',
    });
    expect(prettyJson("\uFEFF[1,2]")).toEqual({ ok: true, text: "[\n  1,\n  2\n]" });
    const invalid = prettyJson("{oops}");
    expect(invalid.ok).toBe(false);
    if (!invalid.ok) expect(invalid.error.length).toBeGreaterThan(0);
  });
});
