import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  buildAPI,
  type BuildContextRef,
  type LocalReferenceRoot,
} from "../../api/build";
import { useConfirm } from "../../hooks/useConfirm";
import { useI18n } from "../../i18n/context";
import { contextRefKey, localBreadcrumbs } from "../../utils/buildContext";
import { formatBytes } from "../../utils/buildFiles";
import { ErrorNotice } from "../chat";
import { FileIcon, FolderIcon } from "../icons";

function currentDirRef(root: LocalReferenceRoot, path: string): BuildContextRef {
  if (!path) return root.ref;
  return {
    type: "local_dir",
    root_id: root.id,
    path,
    label: `本地文件夹 ${root.name}/${path}`,
  };
}

/**
 * 只读本地资料夹选择器：显式授权根、按需列一层目录、选择文件/文件夹作为 @ 引用。
 * 不自动读取任何文件；授权撤销后同时剔除该根的待提交引用。
 */
export function LocalRefsPicker({
  contextRefs,
  onAdd,
  onRemoveRootRefs,
  showHeading = true,
}: {
  contextRefs: BuildContextRef[];
  onAdd: (ref: BuildContextRef) => void;
  onRemoveRootRefs?: (rootId: string) => void;
  /** 嵌在自带标题/说明的 Modal 里时可由调用方隐藏重复标题。 */
  showHeading?: boolean;
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const [selectedRootId, setSelectedRootId] = useState<string | null>(null);
  const [currentPath, setCurrentPath] = useState("");
  const [entryQuery, setEntryQuery] = useState("");
  const [pathInput, setPathInput] = useState("");

  const rootsQuery = useQuery({
    queryKey: ["build", "local-roots"],
    queryFn: buildAPI.localRoots,
    staleTime: 5000,
  });
  const roots = rootsQuery.data?.roots ?? [];
  const activeRoot =
    roots.find((item) => item.id === selectedRootId) ?? roots[0] ?? null;
  const entriesQuery = useQuery({
    queryKey: [
      "build",
      "local-entries",
      activeRoot?.id ?? "",
      currentPath,
      entryQuery,
    ],
    queryFn: () =>
      buildAPI.localEntries(activeRoot?.id ?? "", currentPath, entryQuery),
    enabled: !!activeRoot,
  });

  const invalidateRoots = () => {
    void queryClient.invalidateQueries({ queryKey: ["build", "local-roots"] });
  };
  const invalidateEntries = () => {
    void queryClient.invalidateQueries({ queryKey: ["build", "local-entries"] });
  };

  const addRoot = useMutation({
    mutationFn: (path: string) => buildAPI.addLocalRoot(path),
    onSuccess: () => {
      setPathInput("");
      invalidateRoots();
    },
  });
  const removeRoot = useMutation({
    mutationFn: (rootId: string) => buildAPI.removeLocalRoot(rootId),
    onSuccess: (_data, rootId) => {
      onRemoveRootRefs?.(rootId);
      if (selectedRootId === rootId) {
        setSelectedRootId(null);
        setCurrentPath("");
        setEntryQuery("");
      }
      invalidateRoots();
      invalidateEntries();
    },
  });

  const submitRoot = (event: FormEvent) => {
    event.preventDefault();
    const value = pathInput.trim();
    if (!value || addRoot.isPending) return;
    addRoot.mutate(value);
  };
  const selectRoot = (root: LocalReferenceRoot) => {
    setSelectedRootId(root.id);
    setCurrentPath("");
    setEntryQuery("");
  };
  const browse = (path: string) => {
    setCurrentPath(path);
    setEntryQuery("");
  };
  const askRemoveRoot = async (root: LocalReferenceRoot) => {
    const ok = await confirm({
      title: t("build.localRefsRemoveTitle", { name: root.name }),
      message: t("build.localRefsRemoveMessage"),
      confirmLabel: t("build.localRefsRemove"),
      cancelLabel: t("common.cancel"),
      tone: "danger",
    });
    if (ok) removeRoot.mutate(root.id);
  };

  const selectedKeys = new Set(contextRefs.map(contextRefKey));
  const entries = entriesQuery.data?.entries ?? [];
  const currentRef = activeRoot
    ? (entriesQuery.data?.current_ref ?? currentDirRef(activeRoot, currentPath))
    : null;
  const currentSelected = currentRef
    ? selectedKeys.has(contextRefKey(currentRef))
    : false;

  return (
    <section
      className="space-y-2.5"
      data-testid="local-refs-picker"
      aria-label={t("build.localRefsTitle")}
    >
      {showHeading && (
        <>
          <h3 className="a-section-title">{t("build.localRefsTitle")}</h3>
          <p className="text-[11px] leading-relaxed text-ink-subtle">
            {t("build.localRefsPromise")}
          </p>
        </>
      )}

      {rootsQuery.isLoading && (
        <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
      )}
      {rootsQuery.isError && (
        <ErrorNotice message={(rootsQuery.error as Error).message} />
      )}
      {rootsQuery.data && roots.length === 0 && (
        <p className="text-[11px] text-ink-subtle">{t("build.localRefsEmpty")}</p>
      )}
      {roots.length > 0 && (
        <ul
          className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle"
          data-testid="local-refs-roots"
        >
          {roots.map((root) => {
            const active = activeRoot?.id === root.id;
            return (
              <li
                key={root.id}
                className={`flex flex-wrap items-center gap-2 px-2.5 py-2 ${
                  active ? "bg-accent-soft/40" : ""
                }`}
              >
                <button
                  type="button"
                  className="flex min-w-0 flex-1 items-center gap-2 text-left"
                  aria-pressed={active}
                  onClick={() => selectRoot(root)}
                >
                  <FolderIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[11px] font-medium text-ink">
                      {root.name}
                    </span>
                    <span
                      className="block truncate font-mono text-[10px] text-ink-subtle"
                      title={root.path}
                    >
                      {root.path}
                    </span>
                  </span>
                </button>
                {active && (
                  <span className="shrink-0 text-[10px] text-accent-ink">
                    {t("build.localRefsBrowsing")}
                  </span>
                )}
                <button
                  type="button"
                  className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                  disabled={removeRoot.isPending}
                  onClick={() => void askRemoveRoot(root)}
                >
                  {t("build.localRefsRemove")}
                </button>
              </li>
            );
          })}
        </ul>
      )}

      <form className="flex flex-wrap items-center gap-1.5" onSubmit={submitRoot}>
        <input
          className="a-input min-w-[12rem] flex-1 !py-1 text-[11px]"
          aria-label={t("build.localRefsAddPlaceholder")}
          placeholder={t("build.localRefsAddPlaceholder")}
          value={pathInput}
          onChange={(event) => setPathInput(event.target.value)}
        />
        <button
          type="submit"
          className="a-btn a-btn-outline !py-1 text-[11px]"
          disabled={addRoot.isPending || !pathInput.trim()}
        >
          {addRoot.isPending
            ? t("build.localRefsAdding")
            : t("build.localRefsAddButton")}
        </button>
      </form>
      {addRoot.isError && <ErrorNotice message={(addRoot.error as Error).message} />}
      {removeRoot.isError && (
        <ErrorNotice message={(removeRoot.error as Error).message} />
      )}

      {activeRoot && currentRef && (
        <div
          className="space-y-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken/40 p-2.5"
          data-testid="local-refs-browser"
        >
          <div className="flex flex-wrap items-center gap-x-1 gap-y-0.5 text-[10px] text-ink-subtle">
            {localBreadcrumbs(activeRoot.name, currentPath).map((crumb, index, all) => (
              <span key={crumb.path || "root"} className="inline-flex items-center gap-1">
                {index > 0 && <span aria-hidden>/</span>}
                <button
                  type="button"
                  className={`rounded px-1 py-0.5 hover:bg-surface-hover ${
                    index === all.length - 1 ? "font-medium text-ink" : ""
                  }`}
                  onClick={() => browse(crumb.path)}
                >
                  {crumb.label}
                </button>
              </span>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
              disabled={currentSelected}
              onClick={() => onAdd(currentRef)}
            >
              {currentSelected
                ? t("build.localRefsSelected")
                : t("build.localRefsRootCurrent")}
            </button>
            <input
              className="a-input min-w-[10rem] flex-1 !py-0.5 text-[10px]"
              aria-label={t("build.localRefsFilterPlaceholder")}
              placeholder={t("build.localRefsFilterPlaceholder")}
              value={entryQuery}
              onChange={(event) => setEntryQuery(event.target.value)}
            />
          </div>

          {entriesQuery.isLoading && (
            <p className="text-[10px] text-ink-subtle">{t("common.loading")}</p>
          )}
          {entriesQuery.isError && (
            <ErrorNotice message={(entriesQuery.error as Error).message} />
          )}
          {entriesQuery.data && entries.length === 0 && (
            <p className="text-[10px] text-ink-subtle">
              {entryQuery
                ? t("build.localRefsNoMatch")
                : t("build.localRefsEmptyFolder")}
            </p>
          )}
          {entries.length > 0 && (
            <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle bg-surface">
              {entries.map((entry) => {
                const selected = selectedKeys.has(contextRefKey(entry.ref));
                return (
                  <li
                    key={entry.path}
                    className="flex flex-wrap items-center gap-2 px-2 py-1.5"
                  >
                    {entry.kind === "dir" ? (
                      <FolderIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
                    ) : (
                      <FileIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
                    )}
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[11px] text-ink">
                        {entry.name}
                      </span>
                      {entry.kind === "file" && (
                        <span className="block text-[10px] text-ink-subtle">
                          {formatBytes(entry.size ?? undefined)}
                          {entry.mtime
                            ? ` · ${new Date(entry.mtime).toLocaleString()}`
                            : ""}
                        </span>
                      )}
                    </span>
                    {entry.kind === "dir" && (
                      <button
                        type="button"
                        className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                        onClick={() => browse(entry.path)}
                      >
                        {t("build.localRefsEnter")}
                      </button>
                    )}
                    {entry.kind === "file" && !entry.supported ? (
                      <span className="shrink-0 text-[10px] text-ink-subtle">
                        {t("build.localRefsUnsupported")}
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                        disabled={selected}
                        onClick={() => onAdd(entry.ref)}
                      >
                        {selected
                          ? t("build.localRefsSelected")
                          : t("build.localRefsAdd")}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          {entriesQuery.data?.truncated && (
            <p className="text-[10px] text-ink-subtle">
              {t("build.localRefsTruncated")}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
