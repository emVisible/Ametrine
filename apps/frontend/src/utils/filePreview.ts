// src/utils/filePreview.ts
// 文件预览的纯逻辑：按扩展名归类、语法高亮语言、Markdown 相对链接解析与 CSV/JSON 预览转换。
// 不触碰 DOM/网络，组件与测试共用同一套判据。
import type { BuildTreeNode } from "../api/build";

export type FilePreviewKind =
  | "markdown"
  | "html"
  | "svg"
  | "image"
  | "pdf"
  | "json"
  | "csv"
  | "code"
  | "text"
  | "binary";

export interface MarkdownFileTarget {
  path: string;
  isDirectory: boolean;
}

const IMAGE_SUFFIXES = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp", "ico", "avif"]);
const MARKDOWN_SUFFIXES = new Set(["md", "markdown"]);
const HTML_SUFFIXES = new Set(["html", "htm"]);

export const CODE_LANGUAGE_BY_SUFFIX: Record<string, string> = {
  py: "python",
  pyi: "python",
  pyw: "python",
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  jsx: "jsx",
  ts: "typescript",
  mts: "typescript",
  cts: "typescript",
  tsx: "tsx",
  json: "json",
  sh: "bash",
  bash: "bash",
  zsh: "bash",
  fish: "bash",
  sql: "sql",
  css: "css",
  scss: "scss",
  sass: "scss",
  less: "less",
  xml: "markup",
  xsl: "markup",
  vue: "markup",
  svelte: "markup",
  yml: "yaml",
  yaml: "yaml",
  toml: "toml",
  ini: "ini",
  cfg: "ini",
  go: "go",
  rs: "rust",
  java: "java",
  kt: "kotlin",
  kts: "kotlin",
  c: "c",
  h: "c",
  cc: "cpp",
  cpp: "cpp",
  cxx: "cpp",
  hpp: "cpp",
  hh: "cpp",
  cs: "csharp",
  rb: "ruby",
  php: "php",
  swift: "swift",
  lua: "lua",
  r: "r",
  dart: "dart",
  diff: "diff",
  patch: "diff",
  graphql: "graphql",
  gql: "graphql",
  proto: "protobuf",
  tf: "hcl",
  hcl: "hcl",
  ps1: "powershell",
  bat: "batch",
  cmd: "batch",
  dockerfile: "docker",
  makefile: "makefile",
};

const CODE_FILENAMES: Record<string, string> = {
  dockerfile: "docker",
  containerfile: "docker",
  makefile: "makefile",
  gnumakefile: "makefile",
  rakefile: "ruby",
  gemfile: "ruby",
};

export function fileName(path: string): string {
  return path.split("/").filter(Boolean).pop() ?? path;
}

export function fileDir(path: string): string {
  const idx = path.lastIndexOf("/");
  return idx > 0 ? path.slice(0, idx) : "";
}

/** 取最后一段扩展名（小写）；点文件如 .gitignore 不算扩展名。 */
export function fileSuffix(path: string): string {
  const name = fileName(path);
  const idx = name.lastIndexOf(".");
  if (idx <= 0 || idx === name.length - 1) return "";
  return name.slice(idx + 1).toLowerCase();
}

export function previewKindFor(path: string, isBinary = false): FilePreviewKind {
  const suffix = fileSuffix(path);
  if (suffix === "svg") return "svg";
  if (IMAGE_SUFFIXES.has(suffix)) return "image";
  if (suffix === "pdf") return "pdf";
  if (isBinary) return "binary";
  if (MARKDOWN_SUFFIXES.has(suffix)) return "markdown";
  if (HTML_SUFFIXES.has(suffix)) return "html";
  if (suffix === "json") return "json";
  if (suffix === "csv" || suffix === "tsv") return "csv";
  if (suffix && suffix in CODE_LANGUAGE_BY_SUFFIX) return "code";
  if (CODE_FILENAMES[fileName(path).toLowerCase()]) return "code";
  return "text";
}

export function languageForFile(path: string): string {
  const suffix = fileSuffix(path);
  if (suffix && CODE_LANGUAGE_BY_SUFFIX[suffix]) return CODE_LANGUAGE_BY_SUFFIX[suffix];
  const special = CODE_FILENAMES[fileName(path).toLowerCase()];
  return special ?? "text";
}

export function isRenderableImagePath(path: string): boolean {
  const suffix = fileSuffix(path);
  return suffix === "svg" || IMAGE_SUFFIXES.has(suffix);
}

/** 有「渲染视图 / 原文」两种有意义形态的类型。 */
export function canTogglePreview(kind: FilePreviewKind): boolean {
  return (
    kind === "markdown" ||
    kind === "html" ||
    kind === "svg" ||
    kind === "json" ||
    kind === "csv" ||
    kind === "code"
  );
}

export function collectFiles(nodes: BuildTreeNode[]): BuildTreeNode[] {
  const out: BuildTreeNode[] = [];
  const walk = (items: BuildTreeNode[]) => {
    for (const node of items) {
      if (node.kind === "file") out.push(node);
      else if (node.children?.length) walk(node.children);
    }
  };
  walk(nodes);
  return out;
}

export function filterFiles(nodes: BuildTreeNode[], query: string): BuildTreeNode[] {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  return collectFiles(nodes).filter((node) => node.path.toLowerCase().includes(q));
}

function decodePath(raw: string): string {
  if (!raw.includes("%")) return raw;
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

/**
 * 解析 Markdown 文件里的相对/工作区内链接：
 * - 相对当前文件所在目录解析（`../` 可回到项目根，但不能越过）；
 * - 以 `/` 开头的路径：能匹配项目根绝对路径就剥掉前缀，否则按工作区根相对路径；
 * - 外链（http/mailto 等）、页内锚点 `#...`、协议相对 `//host` 返回 null，保留普通链接行为。
 */
export function resolveMarkdownFileTarget(
  currentPath: string,
  href: string | null | undefined,
  rootPath?: string | null,
): MarkdownFileTarget | null {
  if (!href) return null;
  let raw = href.trim();
  if (!raw || raw.startsWith("#") || raw.startsWith("?") || raw.startsWith("//")) return null;
  const root = (rootPath || "").trim().replace(/\\/g, "/").replace(/\/+$/, "");
  if (raw.startsWith("file://")) {
    try {
      const parsed = new URL(raw);
      if (parsed.host && parsed.host !== "localhost") return null;
      raw = decodePath(parsed.pathname);
      if (!raw.startsWith("/")) raw = `/${raw}`;
    } catch {
      return null;
    }
  } else {
    if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(raw)) return null;
    raw = raw.replace(/^<|>$/g, "");
    raw = raw.split(/[?#]/, 1)[0] ?? raw;
    raw = decodePath(raw).replace(/\\/g, "/");
  }
  if (!raw) return null;

  const isAbsolute = raw.startsWith("/");
  if (isAbsolute && root) {
    if (raw === root) raw = "";
    else if (raw.startsWith(`${root}/`)) raw = raw.slice(root.length + 1);
  }
  if (raw.startsWith("/")) raw = raw.replace(/^\/+/, "");
  const trailingSlash = raw.endsWith("/");
  const baseParts = isAbsolute
    ? []
    : currentPath.split("/").slice(0, -1).filter(Boolean);
  const parts: string[] = [...baseParts];
  for (const segment of raw.split("/")) {
    if (!segment || segment === ".") continue;
    if (segment === "..") {
      if (!parts.length) return null;
      parts.pop();
      continue;
    }
    parts.push(segment);
  }
  const path = parts.join("/");
  return { path, isDirectory: trailingSlash || path === "" };
}

export interface DelimitedPreview {
  rows: string[][];
  truncatedRows: boolean;
  truncatedCols: boolean;
}

export const DELIMITED_MAX_ROWS = 500;
export const DELIMITED_MAX_COLS = 50;

/** 解析 CSV/TSV：支持引号转义、引号内换行、CRLF；超过上限截断并标记。 */
export function parseDelimited(
  text: string,
  delimiter = ",",
  maxRows = DELIMITED_MAX_ROWS,
  maxCols = DELIMITED_MAX_COLS,
): DelimitedPreview {
  const input = text.replace(/^\uFEFF/, "");
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let inQuotes = false;
  let truncatedCols = false;
  let truncatedRows = false;

  const pushField = () => {
    if (row.length < maxCols) row.push(field);
    else truncatedCols = true;
    field = "";
  };
  const pushRow = (): boolean => {
    pushField();
    if (!(row.length === 1 && row[0] === "")) {
      if (rows.length >= maxRows) {
        truncatedRows = true;
        return false;
      }
      rows.push(row);
    }
    row = [];
    return true;
  };

  let i = 0;
  while (i < input.length) {
    const ch = input[i]!;
    if (inQuotes) {
      if (ch === '"') {
        if (input[i + 1] === '"') {
          field += '"';
          i += 2;
          continue;
        }
        inQuotes = false;
        i += 1;
        continue;
      }
      field += ch;
      i += 1;
      continue;
    }
    if (ch === '"' && field === "") {
      inQuotes = true;
      i += 1;
      continue;
    }
    if (ch === delimiter) {
      pushField();
      i += 1;
      continue;
    }
    if (ch === "\r" || ch === "\n") {
      if (ch === "\r" && input[i + 1] === "\n") i += 1;
      i += 1;
      if (!pushRow()) break;
      continue;
    }
    field += ch;
    i += 1;
  }
  if (i >= input.length && (field !== "" || row.length > 0 || inQuotes)) {
    pushRow();
  }
  return { rows, truncatedRows, truncatedCols };
}

export function prettyJson(
  text: string,
): { ok: true; text: string } | { ok: false; error: string } {
  try {
    const parsed: unknown = JSON.parse(text.replace(/^\uFEFF/, ""));
    return { ok: true, text: JSON.stringify(parsed, null, 2) ?? "null" };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}
