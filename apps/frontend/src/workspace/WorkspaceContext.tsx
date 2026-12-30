// PA 与 Build 共享的 workspace 上下文：URL `?workspace=` > localStorage > 首个可用工作区。
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { buildAPI } from "../api/build";
import { WorkspaceContext, type WorkspaceContextValue } from "./useWorkspace";
import {
  buildCanonicalWorkspaceSearchParams,
  buildWorkspaceSwitchSearchParams,
  resolveActiveWorkspaceId,
} from "./workspaceState";

export const WORKSPACE_STORAGE_KEY = "ametrine.build.selectedProjectId";
export const WORKSPACE_QUERY_KEY = "workspace";

function storageGet(): string | null {
  try {
    if (typeof localStorage === "undefined") return null;
    return localStorage.getItem(WORKSPACE_STORAGE_KEY);
  } catch {
    return null;
  }
}

function storageSet(id: string | null) {
  try {
    if (typeof localStorage === "undefined") return;
    if (id) localStorage.setItem(WORKSPACE_STORAGE_KEY, id);
    else localStorage.removeItem(WORKSPACE_STORAGE_KEY);
  } catch {
    /* 隐私模式下仅本次会话生效 */
  }
}

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const [switcherOpen, setSwitcherOpen] = useState(false);
  const [manageRequest, setManageRequest] = useState(0);
  const [projectStateRequest, setProjectStateRequest] = useState(0);

  const query = useQuery({
    queryKey: ["build", "workspaces"],
    queryFn: buildAPI.allWorkspaces,
    staleTime: 15_000,
    refetchInterval: 30_000,
  });

  const allWorkspaces = useMemo(
    () => (query.data ?? []).filter((item) => item.kind !== "worktree"),
    [query.data],
  );
  const workspaces = useMemo(
    () => allWorkspaces.filter((item) => !item.archived),
    [allWorkspaces],
  );
  const urlWorkspace =
    searchParams.get(WORKSPACE_QUERY_KEY) || searchParams.get("project_id");
  const activeWorkspaceId = resolveActiveWorkspaceId({
    urlWorkspace,
    storedId: storageGet(),
    workspaces,
  });
  const activeWorkspace =
    workspaces.find((item) => item.id === activeWorkspaceId) ?? null;

  // URL 变化（例如从链接进入带 ?workspace= 的页面）同步到最近选择；
  // 无效/归档 id 回退到可用 workspace 并规范 URL（旧 project_id 迁为 workspace）。
  // 只写外部存储与 URL，不额外维护 state 副本。
  useEffect(() => {
    if (!query.isSuccess) return;
    storageSet(activeWorkspaceId);
    const canonical = buildCanonicalWorkspaceSearchParams(searchParams, activeWorkspaceId);
    if (canonical) setSearchParams(canonical, { replace: true });
  }, [query.isSuccess, activeWorkspaceId, searchParams, setSearchParams]);

  const setActiveWorkspaceId = useCallback(
    (id: string | null) => {
      storageSet(id);
      setSearchParams(buildWorkspaceSwitchSearchParams(searchParams, id), {
        replace: true,
      });
    },
    [searchParams, setSearchParams],
  );

  const refresh = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
  }, [queryClient]);

  const requestOpenSwitcher = useCallback(() => setSwitcherOpen(true), []);
  const requestManageWorkspace = useCallback(() => setManageRequest((n) => n + 1), []);
  const requestProjectState = useCallback(() => setProjectStateRequest((n) => n + 1), []);

  const value = useMemo<WorkspaceContextValue>(
    () => ({
      workspaces,
      allWorkspaces,
      activeWorkspace,
      activeWorkspaceId: activeWorkspace?.id ?? null,
      setActiveWorkspaceId,
      loading: query.isLoading,
      error: query.isError ? (query.error as Error) : null,
      refresh,
      switcherOpen,
      setSwitcherOpen,
      requestOpenSwitcher,
      manageRequest,
      requestManageWorkspace,
      projectStateRequest,
      requestProjectState,
    }),
    [
      workspaces,
      allWorkspaces,
      activeWorkspace,
      setActiveWorkspaceId,
      query.isLoading,
      query.isError,
      query.error,
      refresh,
      switcherOpen,
      requestOpenSwitcher,
      manageRequest,
      requestManageWorkspace,
      projectStateRequest,
      requestProjectState,
    ],
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}
