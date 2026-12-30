// PA 与 Build 共享的 workspace 上下文：URL `?workspace=` > localStorage > 首个可用工作区。
import { useCallback, useMemo, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { buildAPI } from "../api/build";
import { WorkspaceContext, type WorkspaceContextValue } from "./useWorkspace";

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
  const [selectedId, setSelectedId] = useState<string | null>(() => storageGet());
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
  const candidate = urlWorkspace || selectedId;
  const activeWorkspace =
    workspaces.find((item) => item.id === candidate) ?? workspaces[0] ?? null;

  const setActiveWorkspaceId = useCallback(
    (id: string | null) => {
      setSelectedId(id);
      storageSet(id);
      const next = new URLSearchParams(searchParams);
      if (id) next.set(WORKSPACE_QUERY_KEY, id);
      else next.delete(WORKSPACE_QUERY_KEY);
      setSearchParams(next, { replace: true });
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
