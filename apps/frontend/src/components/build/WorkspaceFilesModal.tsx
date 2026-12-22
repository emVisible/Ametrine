// 工作区文件弹层：可折叠文件树 + 筛选 + 渲染/原文预览 + 在 Finder 中显示/打开。
import { useMemo, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { buildAPI, type BuildTreeNode } from "../../api/build";
import { useI18n } from "../../i18n/context";
import { Modal, SearchInput } from "../ui";
import { ErrorNotice } from "../chat";
import {
  ChevronDownIcon,
  ChevronRightIcon,
  FileIcon,
  FolderIcon,
  RefreshIcon,
} from "../icons";
import { FilePreview } from "./FilePreview";
import { formatBytes } from "../../utils/buildFiles";
import {
  fileDir,
  filterFiles,
  type MarkdownFileTarget,
} from "../../utils/filePreview";

function withAncestors(prev: Set<string>, filePath: string | null): Set<string> {
  if (!filePath) return prev;
  const parts = filePath.split("/");
  if (parts.length <= 1) return prev;
  const next = new Set(prev);
  let acc = "";
  for (let i = 0; i < parts.length - 1; i += 1) {
    acc = acc ? `${acc}/${parts[i]}` : parts[i]!;
    next.add(acc);
  }
  return next;
}

function withDirChain(prev: Set<string>, dirPath: string): Set<string> {
  if (!dirPath) return prev;
  const next = new Set(prev);
  let acc = "";
  for (const part of dirPath.split("/")) {
    acc = acc ? `${acc}/${part}` : part;
    next.add(acc);
  }
  return next;
}

export function WorkspaceFilesModal({
  open,
  onClose,
  workspaceId,
  workspaceRoot,
  selectedPath,
  onSelectPath,
}: {
  open: boolean;
  onClose: () => void;
  workspaceId: string | null;
  workspaceRoot?: string;
  selectedPath: string | null;
  onSelectPath: (path: string | null) => void;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  // 弹层随打开挂载：折叠状态按初始选中文件展开父目录（从 Markdown 链接跳入时直接可见）。
  const [expanded, setExpanded] = useState<Set<string>>(() =>
    withAncestors(new Set<string>(), selectedPath),
  );
  const [filter, setFilter] = useState("");

  const workspaceTree = useQuery({
    queryKey: ["build", "tree", workspaceId],
    queryFn: () => buildAPI.workspaceTree(workspaceId!),
    enabled: open && !!workspaceId,
    staleTime: 0,
  });
  const fileContent = useQuery({
    queryKey: ["build", "file", workspaceId, selectedPath],
    queryFn: () => buildAPI.workspaceFile(workspaceId!, selectedPath!),
    enabled: open && !!workspaceId && !!selectedPath,
    staleTime: 0,
  });
  const revealRoot = useMutation({
    mutationFn: () => buildAPI.revealWorkspaceFile(workspaceId!, ""),
  });

  const toggleDir = (path: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };

  const openTarget = (target: MarkdownFileTarget) => {
    if (!target.isDirectory) {
      setExpanded((prev) => withAncestors(prev, target.path));
      onSelectPath(target.path);
      return;
    }
    if (!target.path) return;
    setFilter("");
    setExpanded((prev) => withDirChain(prev, target.path));
  };

  const refresh = () => {
    void workspaceTree.refetch();
    if (selectedPath) void fileContent.refetch();
    if (workspaceId) {
      void queryClient.invalidateQueries({
        queryKey: ["build", "file-raw", workspaceId],
      });
    }
  };

  const trimmedFilter = filter.trim();
  const matches = useMemo(
    () => filterFiles(workspaceTree.data?.children ?? [], trimmedFilter),
    [workspaceTree.data, trimmedFilter],
  );

  const renderTree = (nodes: BuildTreeNode[], depth: number): ReactNode =>
    nodes.map((node) => {
      const indent = `${6 + depth * 12}px`;
      if (node.kind === "dir") {
        const isOpen = expanded.has(node.path);
        return (
          <div key={node.path}>
            <button
              type="button"
              aria-expanded={isOpen}
              onClick={() => toggleDir(node.path)}
              title={node.path}
              className="flex w-full items-center gap-1.5 rounded-[--radius-xs] px-1.5 py-1 text-left font-mono text-[11px] text-ink-muted transition-ui hover:bg-surface-sunken hover:text-ink"
              style={{ paddingLeft: indent }}
            >
              {isOpen ? (
                <ChevronDownIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
              ) : (
                <ChevronRightIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
              )}
              <FolderIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
              <span className="min-w-0 flex-1 truncate font-medium">{node.name}</span>
            </button>
            {isOpen &&
              (node.children?.length ? (
                renderTree(node.children, depth + 1)
              ) : (
                <p
                  className="m-0 py-1 text-[10px] text-ink-subtle"
                  style={{ paddingLeft: `${6 + (depth + 1) * 12}px` }}
                >
                  {t("build.folderNotListed")}
                </p>
              ))}
          </div>
        );
      }
      const selected = selectedPath === node.path;
      return (
        <button
          key={node.path}
          type="button"
          aria-current={selected ? "true" : undefined}
          title={node.path}
          onClick={() => onSelectPath(node.path)}
          className={`flex w-full items-center gap-1.5 rounded-[--radius-xs] px-1.5 py-1 text-left font-mono text-[11px] transition-ui ${
            selected
              ? "bg-surface font-medium text-ink"
              : "text-ink-muted hover:bg-surface-sunken hover:text-ink"
          }`}
          style={{ paddingLeft: indent }}
        >
          <span className="h-3.5 w-3.5 shrink-0" aria-hidden />
          <FileIcon
            className={`h-3.5 w-3.5 shrink-0 ${selected ? "text-accent" : "text-ink-subtle"}`}
          />
          <span className="min-w-0 flex-1 truncate">{node.name}</span>
          <span className="shrink-0 text-[10px] font-normal text-ink-subtle">
            {formatBytes(node.size)}
          </span>
        </button>
      );
    });

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t("build.files")}
      description={workspaceRoot}
      width="max-w-6xl"
    >
      {!workspaceId ? (
        <p className="m-0 text-[11px] text-ink-subtle">{t("build.selectFileHint")}</p>
      ) : (
        <>
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <p className="m-0 min-w-0 flex-1 text-[11px] text-ink-subtle">
              {t("build.filesHint")}
            </p>
            <div className="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                onClick={refresh}
              >
                <RefreshIcon className="h-3.5 w-3.5" />
                {t("build.refreshFiles")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                disabled={revealRoot.isPending}
                onClick={() => revealRoot.mutate()}
              >
                <FolderIcon className="h-3.5 w-3.5" />
                {revealRoot.isPending
                  ? t("common.loading")
                  : t("build.openFolderInFinder")}
              </button>
            </div>
          </div>
          {revealRoot.isError && (
            <div className="mb-2">
              <ErrorNotice
                message={t("build.revealInFinderFailed", {
                  msg: (revealRoot.error as Error).message,
                })}
              />
            </div>
          )}
          <div className="grid gap-3 md:h-[62vh] md:grid-cols-[17rem_minmax(0,1fr)]">
            <aside className="flex max-h-[30vh] min-h-0 flex-col overflow-hidden rounded-[--radius-md] border border-line-subtle md:max-h-none">
              <div className="shrink-0 border-b border-line-subtle p-2">
                <SearchInput
                  value={filter}
                  onValueChange={setFilter}
                  placeholder={t("build.filterFiles")}
                  className="[&_input]:!py-1 [&_input]:!text-[11px]"
                />
              </div>
              <div className="min-h-0 flex-1 overflow-y-auto p-1">
                {workspaceTree.isLoading && (
                  <p className="m-0 p-2 text-[11px] text-ink-subtle">
                    {t("common.loading")}
                  </p>
                )}
                {workspaceTree.isError && (
                  <div className="p-2">
                    <ErrorNotice
                      message={(workspaceTree.error as Error).message}
                      onRetry={() => void workspaceTree.refetch()}
                    />
                  </div>
                )}
                {workspaceTree.data &&
                  (trimmedFilter ? (
                    matches.length ? (
                      matches.map((node) => {
                        const selected = selectedPath === node.path;
                        return (
                          <button
                            key={node.path}
                            type="button"
                            aria-current={selected ? "true" : undefined}
                            title={node.path}
                            onClick={() => onSelectPath(node.path)}
                            className={`flex w-full items-start gap-2 rounded-[--radius-xs] px-1.5 py-1.5 text-left transition-ui hover:bg-surface-sunken ${
                              selected ? "bg-surface" : ""
                            }`}
                          >
                            <FileIcon
                              className={`mt-0.5 h-3.5 w-3.5 shrink-0 ${
                                selected ? "text-accent" : "text-ink-subtle"
                              }`}
                            />
                            <span className="min-w-0 flex-1">
                              <span
                                className={`block truncate font-mono text-[11px] ${
                                  selected ? "font-medium text-ink" : "text-ink-muted"
                                }`}
                              >
                                {node.name}
                              </span>
                              <span className="block truncate font-mono text-[10px] text-ink-subtle">
                                {fileDir(node.path) || "./"}
                              </span>
                            </span>
                            <span className="shrink-0 pt-0.5 text-[10px] text-ink-subtle">
                              {formatBytes(node.size)}
                            </span>
                          </button>
                        );
                      })
                    ) : (
                      <p className="m-0 p-2 text-[11px] text-ink-subtle">
                        {t("build.noMatchingFiles")}
                      </p>
                    )
                  ) : workspaceTree.data.children.length ? (
                    renderTree(workspaceTree.data.children, 0)
                  ) : (
                    <p className="m-0 p-2 text-[11px] text-ink-subtle">
                      {t("build.noFiles")}
                    </p>
                  ))}
              </div>
              {workspaceTree.data?.truncated && (
                <p className="m-0 shrink-0 border-t border-line-subtle px-2 py-1.5 text-[10px] text-ink-subtle">
                  {t("build.treeTruncated")}
                </p>
              )}
            </aside>
            <section className="flex h-[55vh] min-h-0 flex-col overflow-hidden rounded-[--radius-md] border border-line-subtle bg-surface-sunken md:h-auto">
              {!selectedPath && (
                <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center">
                  <FileIcon className="h-6 w-6 text-ink-subtle" />
                  <p className="m-0 max-w-xs text-[11px] text-ink-subtle">
                    {t("build.selectFileHint")}
                  </p>
                </div>
              )}
              {selectedPath && fileContent.isLoading && (
                <p className="m-0 p-4 text-[11px] text-ink-subtle">
                  {t("common.loading")}
                </p>
              )}
              {selectedPath && fileContent.isError && (
                <div className="p-3">
                  <ErrorNotice
                    message={(fileContent.error as Error).message}
                    onRetry={() => void fileContent.refetch()}
                  />
                </div>
              )}
              {selectedPath && fileContent.data && (
                <FilePreview
                  key={selectedPath}
                  workspaceId={workspaceId}
                  path={selectedPath}
                  content={fileContent.data}
                  rootPath={workspaceRoot}
                  onOpenTarget={openTarget}
                />
              )}
            </section>
          </div>
        </>
      )}
    </Modal>
  );
}
