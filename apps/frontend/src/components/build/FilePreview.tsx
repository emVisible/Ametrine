// 文件预览：Markdown/HTML/JSON/CSV/代码 默认渲染，可切回原文；图片/PDF/SVG 直接预览。
// 原文与渲染都只读工作区内容；所有网络请求走现有 buildAPI（带用户 JWT）。
import {
  Suspense,
  createElement,
  lazy,
  useEffect,
  useMemo,
  useState,
  type ComponentType,
  type CSSProperties,
  type ReactNode,
} from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import type { SyntaxHighlighterProps } from "react-syntax-highlighter";
import { buildAPI, type BuildFileContent } from "../../api/build";
import { useI18n } from "../../i18n/context";
import { CheckIcon, CopyIcon, FileIcon, FolderIcon } from "../icons";
import { ErrorNotice } from "../chat";
import Markdown, { type MarkdownFileLinks } from "../Markdown";
import { formatBytes } from "../../utils/buildFiles";
import {
  DELIMITED_MAX_COLS,
  DELIMITED_MAX_ROWS,
  canTogglePreview,
  fileDir,
  fileName,
  fileSuffix,
  isRenderableImagePath,
  languageForFile,
  parseDelimited,
  prettyJson,
  previewKindFor,
  resolveMarkdownFileTarget,
  type FilePreviewKind,
  type MarkdownFileTarget,
} from "../../utils/filePreview";

const Highlighter = lazy(async () => {
  const [hl, theme] = await Promise.all([
    import("react-syntax-highlighter/dist/esm/prism-async-light"),
    import("react-syntax-highlighter/dist/esm/styles/prism/one-dark"),
  ]);
  const Prism = hl.default as unknown as ComponentType<SyntaxHighlighterProps>;
  const oneDark = theme.default;
  return {
    default: (props: SyntaxHighlighterProps) =>
      createElement(Prism, { ...props, style: oneDark }),
  };
});

const codeStyle: CSSProperties = {
  margin: 0,
  background: "transparent",
  fontSize: "11.5px",
  lineHeight: 1.65,
  padding: "12px",
  color: "rgba(255,255,255,0.88)",
};

function DarkCode({
  code,
  language,
  lineNumbers = false,
}: {
  code: string;
  language: string;
  lineNumbers?: boolean;
}) {
  return (
    <div className="overflow-hidden rounded-[--radius-md] border border-line-subtle bg-[#1b1d23]">
      <Suspense
        fallback={
          <pre className="m-0 overflow-x-auto whitespace-pre p-3 font-mono text-[11.5px] leading-relaxed text-white/85">
            {code}
          </pre>
        }
      >
        <Highlighter
          language={language || "text"}
          PreTag="div"
          showLineNumbers={lineNumbers}
          customStyle={codeStyle}
          codeTagProps={{ style: { fontFamily: "var(--font-mono)" } }}
          lineNumberStyle={{ minWidth: "2em", opacity: 0.45, fontSize: "10px" }}
        >
          {code}
        </Highlighter>
      </Suspense>
    </div>
  );
}

function useRawFile(workspaceId: string, path: string, enabled: boolean) {
  return useQuery({
    queryKey: ["build", "file-raw", workspaceId, path],
    queryFn: () => buildAPI.workspaceFileRaw(workspaceId, path),
    enabled,
    retry: false,
    staleTime: 0,
  });
}

const liveObjectUrls = new Set<string>();

function useObjectUrl(blob: Blob | undefined): string | null {
  // blob 变化时同步生成新 URL，卸载/替换后回收；StrictMode 的 setup→cleanup→setup
  // 会把回收推迟到微任务，第二次 setup 重新登记后不会误撤仍在显示的 URL。
  const url = useMemo(() => (blob ? URL.createObjectURL(blob) : null), [blob]);
  useEffect(() => {
    if (!url) return;
    liveObjectUrls.add(url);
    return () => {
      liveObjectUrls.delete(url);
      queueMicrotask(() => {
        if (!liveObjectUrls.has(url)) URL.revokeObjectURL(url);
      });
    };
  }, [url]);
  return url;
}

/** Markdown 渲染里的本地图片：同样经鉴权接口取字节，再转 blob URL。 */
function WorkspaceImage({
  workspaceId,
  path,
  alt,
}: {
  workspaceId: string;
  path: string;
  alt: string;
}) {
  const { t } = useI18n();
  const raw = useRawFile(workspaceId, path, true);
  const url = useObjectUrl(raw.data);
  if (raw.isError) {
    return (
      <span
        role="alert"
        className="my-2 inline-flex items-center rounded-[--radius-md] border border-danger-border bg-danger-soft px-2 py-1 text-[11px] text-danger"
      >
        {t("build.imageLoadFailed", { msg: (raw.error as Error).message })}
      </span>
    );
  }
  if (!url) {
    return (
      <span className="my-2 inline-flex h-16 w-40 items-center justify-center rounded-[--radius-md] border border-line-subtle bg-surface text-[10px] text-ink-subtle">
        {t("common.loading")}
      </span>
    );
  }
  return (
    <img
      src={url}
      alt={alt}
      className="my-3 max-w-full rounded-[--radius-md] border border-line-subtle"
    />
  );
}

function BinaryMedia({
  workspaceId,
  path,
  kind,
}: {
  workspaceId: string;
  path: string;
  kind: "image" | "pdf" | "svg";
}) {
  const { t } = useI18n();
  const raw = useRawFile(workspaceId, path, true);
  const url = useObjectUrl(raw.data);
  if (raw.isError) {
    return (
      <div className="p-3">
        <ErrorNotice
          message={(raw.error as Error).message}
          onRetry={() => void raw.refetch()}
        />
      </div>
    );
  }
  if (!url) {
    return (
      <p className="p-4 text-[11px] text-ink-subtle">{t("common.loading")}</p>
    );
  }
  if (kind === "pdf") {
    return (
      <iframe
        title={fileName(path)}
        src={url}
        className="h-full w-full border-0 bg-white"
      />
    );
  }
  return (
    <div className="flex h-full items-center justify-center overflow-auto p-4">
      <img
        src={url}
        alt={fileName(path)}
        className="max-h-full max-w-full rounded-[--radius-sm] object-contain shadow-card"
      />
    </div>
  );
}

function RawText({ content }: { content: string }) {
  return (
    <div className="h-full overflow-auto p-3">
      <pre className="m-0 whitespace-pre-wrap break-words font-mono text-[11.5px] leading-relaxed text-ink">
        {content}
      </pre>
    </div>
  );
}

function JsonView({ text }: { text: string }) {
  const { t } = useI18n();
  const pretty = useMemo(() => prettyJson(text), [text]);
  if (!pretty.ok) {
    return (
      <div className="h-full overflow-auto p-3">
        <p
          role="status"
          className="mb-2 rounded-[--radius-md] border border-warning-border bg-warning-soft px-3 py-2 text-[11px] text-warning"
        >
          {t("build.jsonInvalid", { msg: pretty.error })}
        </p>
        <pre className="m-0 whitespace-pre-wrap break-words font-mono text-[11.5px] leading-relaxed text-ink">
          {text}
        </pre>
      </div>
    );
  }
  return (
    <div className="h-full overflow-auto p-3">
      <DarkCode code={pretty.text} language="json" lineNumbers />
    </div>
  );
}

function CsvView({ text, path }: { text: string; path: string }) {
  const { t } = useI18n();
  const delimiter = fileSuffix(path) === "tsv" ? "\t" : ",";
  const parsed = useMemo(() => parseDelimited(text, delimiter), [text, delimiter]);
  if (parsed.rows.length === 0) {
    return <p className="p-4 text-[11px] text-ink-subtle">{t("build.emptyTable")}</p>;
  }
  const [header, ...rows] = parsed.rows;
  return (
    <div className="h-full overflow-auto">
      {(parsed.truncatedRows || parsed.truncatedCols) && (
        <p className="border-b border-warning-border bg-warning-soft px-3 py-1.5 text-[10.5px] text-warning">
          {t("build.tableTruncated", {
            rows: DELIMITED_MAX_ROWS,
            cols: DELIMITED_MAX_COLS,
          })}
        </p>
      )}
      <table className="a-table w-full">
        <thead className="sticky top-0 z-10">
          <tr>
            {header?.map((cell, index) => (
              <th key={index}>{cell || "\u00a0"}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, rowIndex) => (
            <tr key={rowIndex}>
              {header?.map((_, colIndex) => (
                <td
                  key={colIndex}
                  className="max-w-[26rem] whitespace-pre-wrap break-words align-top"
                >
                  {row[colIndex] ?? ""}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function kindBadge(path: string, kind: FilePreviewKind): string {
  return fileSuffix(path).toUpperCase() || kind.toUpperCase();
}

export function FilePreview({
  workspaceId,
  path,
  content,
  rootPath,
  onOpenTarget,
}: {
  workspaceId: string;
  path: string;
  content: BuildFileContent;
  rootPath?: string;
  onOpenTarget?: (target: MarkdownFileTarget) => void;
}) {
  const { t } = useI18n();
  const kind = previewKindFor(path, content.binary);
  const [view, setView] = useState<"rendered" | "raw">("rendered");
  const [copied, setCopied] = useState(false);
  const toggleable = canTogglePreview(kind) && content.content != null;
  const rendered = !toggleable || view === "rendered";
  const reveal = useMutation({
    mutationFn: () => buildAPI.revealWorkspaceFile(workspaceId, path),
  });

  const copy = async () => {
    if (content.content == null) return;
    try {
      await navigator.clipboard.writeText(content.content);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      /* 非安全上下文下剪贴板不可用 */
    }
  };

  const fileLinks = useMemo<MarkdownFileLinks | undefined>(() => {
    if (kind !== "markdown") return undefined;
    return {
      resolve: (href) => resolveMarkdownFileTarget(path, href, rootPath),
      open: (target) =>
        onOpenTarget?.({
          path: target.path,
          isDirectory: !!target.isDirectory,
        }),
    };
  }, [kind, path, rootPath, onOpenTarget]);

  const markdownImages =
    kind === "markdown"
      ? (src: string, alt: string) => {
          const target = resolveMarkdownFileTarget(path, src, rootPath);
          if (!target || target.isDirectory || !isRenderableImagePath(target.path)) {
            return null;
          }
          return (
            <WorkspaceImage
              workspaceId={workspaceId}
              path={target.path}
              alt={alt}
            />
          );
        }
      : undefined;

  const dir = fileDir(path);
  const meta = [dir, formatBytes(content.size)].filter(Boolean).join(" · ");

  let body: ReactNode;
  if (kind === "binary") {
    body = (
      <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center">
        <FileIcon className="h-6 w-6 text-ink-subtle" />
        <p className="m-0 max-w-xs text-[11px] text-ink-subtle">
          {t("build.binaryFile")}
        </p>
      </div>
    );
  } else if (kind === "image" || kind === "pdf") {
    body = <BinaryMedia workspaceId={workspaceId} path={path} kind={kind} />;
  } else if (kind === "svg" && rendered) {
    body = <BinaryMedia workspaceId={workspaceId} path={path} kind="svg" />;
  } else if (kind === "svg") {
    body = <RawText content={content.content ?? ""} />;
  } else if (!rendered) {
    body = <RawText content={content.content ?? ""} />;
  } else if (kind === "markdown") {
    body = (
      <div className="h-full overflow-auto px-5 py-4">
        <div className="a-prose prose prose-sm max-w-none dark:prose-invert prose-headings:mt-4 prose-headings:mb-2 prose-p:my-2 prose-ul:my-2 prose-ol:my-2 prose-li:my-1">
          <Markdown
            content={content.content ?? ""}
            fileLinks={fileLinks}
            renderImage={markdownImages}
          />
        </div>
      </div>
    );
  } else if (kind === "html") {
    body = (
      <div className="flex h-full flex-col overflow-hidden">
        <iframe
          title={fileName(path)}
          sandbox=""
          srcDoc={content.content ?? ""}
          referrerPolicy="no-referrer"
          className="min-h-0 w-full flex-1 border-0 bg-white"
        />
        <p className="m-0 shrink-0 border-t border-line-subtle bg-surface px-3 py-1 text-[10px] text-ink-subtle">
          {t("build.htmlSandboxed")}
        </p>
      </div>
    );
  } else if (kind === "json") {
    body = <JsonView text={content.content ?? ""} />;
  } else if (kind === "csv") {
    body = <CsvView text={content.content ?? ""} path={path} />;
  } else if (kind === "code") {
    body = (
      <div className="h-full overflow-auto p-3">
        <DarkCode
          code={content.content ?? ""}
          language={languageForFile(path)}
          lineNumbers
        />
      </div>
    );
  } else {
    body = <RawText content={content.content ?? ""} />;
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line-subtle bg-surface px-3 py-2">
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5">
            <FileIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
            <span
              className="truncate font-mono text-[11.5px] font-medium text-ink"
              title={path}
            >
              {fileName(path)}
            </span>
            <span className="shrink-0 rounded-[--radius-xs] bg-surface-sunken px-1.5 py-0.5 text-[10px] font-medium text-ink-subtle">
              {kindBadge(path, kind)}
            </span>
          </div>
          <div className="mt-0.5 truncate font-mono text-[10px] text-ink-subtle" title={path}>
            {meta}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {toggleable && (
            <div
              role="tablist"
              aria-label={t("build.fileViewMode")}
              className="inline-flex rounded-[--radius-md] border border-line-subtle bg-surface-sunken p-0.5"
            >
              {(["rendered", "raw"] as const).map((option) => (
                <button
                  key={option}
                  type="button"
                  role="tab"
                  aria-selected={view === option}
                  onClick={() => setView(option)}
                  className={`rounded-[--radius-sm] px-2 py-0.5 text-[11px] transition-ui ${
                    view === option
                      ? "bg-surface font-medium text-ink shadow-card"
                      : "text-ink-subtle hover:text-ink"
                  }`}
                >
                  {option === "rendered"
                    ? t("build.renderedView")
                    : t("build.rawView")}
                </button>
              ))}
            </div>
          )}
          {content.content != null && (
            <button
              type="button"
              className="a-btn a-btn-ghost !px-1.5 !py-1"
              title={t("build.copyContent")}
              aria-label={t("build.copyContent")}
              onClick={() => void copy()}
            >
              {copied ? (
                <CheckIcon className="h-3.5 w-3.5 text-success" />
              ) : (
                <CopyIcon className="h-3.5 w-3.5" />
              )}
            </button>
          )}
          <button
            type="button"
            className="a-btn a-btn-outline !py-1 text-[11px]"
            disabled={reveal.isPending}
            onClick={() => reveal.mutate()}
          >
            <FolderIcon className="h-3.5 w-3.5" />
            {reveal.isPending ? t("common.loading") : t("build.revealInFinder")}
          </button>
        </div>
        {reveal.isError && (
          <p role="alert" className="m-0 w-full text-[10px] text-danger">
            {t("build.revealInFinderFailed", {
              msg: (reveal.error as Error).message,
            })}
          </p>
        )}
      </header>
      {content.truncated && content.content != null && (
        <div className="shrink-0 border-b border-warning-border bg-warning-soft px-3 py-1.5 text-[10.5px] text-warning">
          {t("build.truncatedFile")}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-hidden">{body}</div>
    </div>
  );
}
