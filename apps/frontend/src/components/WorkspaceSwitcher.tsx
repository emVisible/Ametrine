import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { buildAPI, type BuildWorkspace } from "../api/build";
import { useWorkspace } from "../workspace/useWorkspace";
import { accessLabelKey, basenameOfPath, filterWorkspaces } from "../utils/workspace";
import { useI18n } from "../i18n/context";
import { ErrorNotice } from "./chat";
import { FolderPickerButton } from "./build/FolderPickerButton";
import {
  CheckIcon,
  ChevronDownIcon,
  FolderIcon,
  PlusIcon,
  SearchIcon,
  SettingsIcon,
  SparkIcon,
} from "./icons";

export function WorkspaceSwitcher({
  onManage,
  onOpenProjectState,
  onSelected,
  compact = false,
}: {
  onManage?: (workspace: BuildWorkspace) => void;
  onOpenProjectState?: (workspace: BuildWorkspace) => void;
  onSelected?: (workspace: BuildWorkspace) => void;
  compact?: boolean;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const {
    workspaces,
    activeWorkspace,
    activeWorkspaceId,
    setActiveWorkspaceId,
    loading,
    error,
    refresh,
    switcherOpen: open,
    setSwitcherOpen: setOpen,
  } = useWorkspace();
  const [query, setQuery] = useState("");
  const [newName, setNewName] = useState("");
  const [pickedPath, setPickedPath] = useState<string | null>(null);
  const [createError, setCreateError] = useState<string | null>(null);
  const [alignRight, setAlignRight] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDoc = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, setOpen]);

  // 面板默认向左对齐；靠近视口右侧（如 Amy 顶部栏右端）时改为右对齐，避免被视口/容器裁切。
  useEffect(() => {
    if (!open) return;
    const update = () => {
      const el = rootRef.current;
      if (!el || typeof window === "undefined") return;
      const rect = el.getBoundingClientRect();
      const panelWidth = Math.min(336, window.innerWidth - 32);
      setAlignRight(rect.left + panelWidth > window.innerWidth - 8);
    };
    update();
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, [open]);

  const filtered = useMemo(
    () => filterWorkspaces(workspaces, query),
    [workspaces, query],
  );
  const readOnly = Boolean(
    activeWorkspace &&
      (activeWorkspace.can_write === false || activeWorkspace.access === "read"),
  );

  const createWorkspace = useMutation({
    mutationFn: (body: { name?: string; path?: string; slug?: string }) =>
      buildAPI.createWorkspace(body),
    onSuccess: (workspace) => {
      queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
      setActiveWorkspaceId(workspace.id);
      setNewName("");
      setPickedPath(null);
      setCreateError(null);
      setQuery("");
      setOpen(false);
      onSelected?.(workspace);
    },
    onError: (err: Error) => setCreateError(err.message),
  });

  const createBlank = () => {
    setCreateError(null);
    const name = newName.trim();
    createWorkspace.mutate({
      name: name || t("workspace.blankDefaultName"),
      slug: name ? undefined : `workspace-${Date.now().toString(36)}`,
    });
  };

  const createFromPath = (path: string) => {
    setPickedPath(path);
    setCreateError(null);
    createWorkspace.mutate({
      name: newName.trim() || basenameOfPath(path),
      path,
    });
  };

  const selectWorkspace = (workspace: BuildWorkspace) => {
    setActiveWorkspaceId(workspace.id);
    setOpen(false);
    onSelected?.(workspace);
  };

  return (
    <div ref={rootRef} className="relative shrink-0" data-testid="workspace-switcher">
      <button
        type="button"
        aria-label={t("workspace.switchTitle")}
        aria-expanded={open}
        aria-haspopup="listbox"
        title={activeWorkspace?.root_path || t("workspace.none")}
        onClick={() => setOpen(!open)}
        className="inline-flex h-7 min-w-0 max-w-[12rem] items-center gap-1.5 rounded-full bg-surface-sunken px-2.5 text-[11px] font-medium text-ink transition-colors hover:bg-surface-hover"
      >
        <FolderIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
        <span className="truncate">
          {activeWorkspace?.name ?? (compact ? t("workspace.noneShort") : t("workspace.none"))}
        </span>
        {activeWorkspace?.shared && (
          <span className="shrink-0 rounded-full bg-surface px-1.5 text-[9px] text-ink-subtle">
            {t("workspace.shared")}
          </span>
        )}
        <ChevronDownIcon
          className={`h-3 w-3 shrink-0 text-ink-subtle transition-ui ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <div
          role="dialog"
          aria-label={t("workspace.switchTitle")}
          className={`absolute top-full z-50 mt-1.5 max-h-[calc(100dvh-4rem)] w-[21rem] max-w-[calc(100vw-2rem)] overflow-y-auto overscroll-contain rounded-[--radius-xl] border border-line bg-surface p-2 shadow-pop ${
            alignRight ? "right-0" : "left-0"
          }`}
        >
          <div className="flex items-center gap-2 px-1 pb-1.5">
            <p className="min-w-0 flex-1 truncate text-[11px] font-semibold text-ink">
              {t("workspace.switchTitle")}
            </p>
            <button
              type="button"
              aria-label={t("workspace.refresh")}
              title={t("workspace.refresh")}
              className="rounded p-1 text-ink-subtle hover:bg-surface-hover hover:text-ink"
              onClick={refresh}
            >
              <SparkIcon className="h-3.5 w-3.5" />
            </button>
          </div>
          <label className="relative block">
            <SearchIcon className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-subtle" />
            <input
              className="a-input !py-1 pl-8 text-[11px]"
              aria-label={t("workspace.search")}
              placeholder={t("workspace.search")}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
          <div className="mt-2 max-h-60 overflow-y-auto overscroll-contain">
            {loading && (
              <p className="px-2 py-2 text-[11px] text-ink-subtle">{t("common.loading")}</p>
            )}
            {error && (
              <ErrorNotice message={error.message} onRetry={refresh} />
            )}
            {!loading && !error && workspaces.length === 0 && (
              <p className="px-2 py-2 text-[11px] text-ink-subtle">{t("workspace.empty")}</p>
            )}
            {!loading && !error && workspaces.length > 0 && filtered.length === 0 && (
              <p className="px-2 py-2 text-[11px] text-ink-subtle">{t("workspace.noMatch")}</p>
            )}
            <ul role="listbox" className="space-y-0.5">
              {filtered.map((workspace) => {
                const active = workspace.id === activeWorkspaceId;
                const wsReadOnly = workspace.can_write === false || workspace.access === "read";
                return (
                  <li key={workspace.id}>
                    <button
                      type="button"
                      role="option"
                      aria-selected={active}
                      onClick={() => selectWorkspace(workspace)}
                      className={`flex w-full items-start gap-2 rounded-[--radius-md] px-2 py-1.5 text-left transition-ui ${
                        active
                          ? "bg-accent-soft text-accent-ink"
                          : "text-ink-muted hover:bg-surface-hover hover:text-ink"
                      }`}
                    >
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-1.5 text-[12px] font-medium">
                          <span className="truncate">{workspace.name}</span>
                          {workspace.shared && (
                            <span className="shrink-0 rounded-full border border-line-subtle px-1.5 text-[9px] text-ink-subtle">
                              {t("workspace.shared")} · {t(accessLabelKey(workspace) as never)}
                            </span>
                          )}
                          {wsReadOnly && (
                            <span className="shrink-0 rounded-full border border-line-subtle px-1.5 text-[9px] text-ink-subtle">
                              {t("workspace.readonly")}
                            </span>
                          )}
                        </span>
                        <span
                          className="mt-0.5 block truncate font-mono text-[10px] text-ink-subtle"
                          title={workspace.root_path}
                        >
                          {workspace.root_path}
                        </span>
                      </span>
                      {active && <CheckIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />}
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>

          {readOnly && activeWorkspace && (
            <p className="mt-2 px-1 text-[10px] leading-relaxed text-warning">
              {t("workspace.readOnlyHint")}
            </p>
          )}

          {(onOpenProjectState || onManage) && activeWorkspace && (
            <div className="mt-2 flex flex-wrap gap-1.5 border-t border-line-subtle pt-2">
              {onOpenProjectState && (
                <button
                  type="button"
                  className="a-btn a-btn-outline !py-1 text-[11px]"
                  onClick={() => {
                    setOpen(false);
                    onOpenProjectState(activeWorkspace);
                  }}
                >
                  <SparkIcon className="h-3.5 w-3.5" />
                  {t("workspace.projectState")}
                </button>
              )}
              {onManage && (activeWorkspace.can_manage !== false) && (
                <button
                  type="button"
                  className="a-btn a-btn-outline !py-1 text-[11px]"
                  onClick={() => {
                    setOpen(false);
                    onManage(activeWorkspace);
                  }}
                >
                  <SettingsIcon className="h-3.5 w-3.5" />
                  {t("workspace.manage")}
                </button>
              )}
            </div>
          )}

          <div className="mt-2 space-y-2 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/60 p-2">
            <p className="text-[10px] font-medium text-ink-muted">
              {t("workspace.createTitle")}
            </p>
            <input
              className="a-input !py-1 text-[11px]"
              aria-label={t("workspace.nameLabel")}
              placeholder={t("workspace.namePlaceholder")}
              value={newName}
              onChange={(event) => setNewName(event.target.value)}
            />
            <div className="flex flex-wrap items-center gap-2">
              <FolderPickerButton
                label={t("workspace.pickFolder")}
                disabled={createWorkspace.isPending}
                onPick={createFromPath}
              />
              <button
                type="button"
                className="a-btn a-btn-ghost !py-1 text-[11px]"
                disabled={createWorkspace.isPending}
                onClick={createBlank}
              >
                <PlusIcon className="h-3.5 w-3.5" />
                {t("workspace.blankCreate")}
              </button>
            </div>
            <p className="text-[10px] leading-relaxed text-ink-subtle">
              {t("workspace.createHint")}
            </p>
            {createError && (
              <div className="space-y-1.5">
                <ErrorNotice message={createError} />
                {pickedPath && (
                  <button
                    type="button"
                    className="a-btn a-btn-outline !py-1 text-[11px]"
                    disabled={createWorkspace.isPending}
                    onClick={() => {
                      setPickedPath(null);
                      createBlank();
                    }}
                  >
                    {t("workspace.managedFallback")}
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
