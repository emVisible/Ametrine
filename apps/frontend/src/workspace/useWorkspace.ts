import { createContext, useContext } from "react";
import type { BuildWorkspace } from "../api/build";

export interface WorkspaceContextValue {
  workspaces: BuildWorkspace[];
  allWorkspaces: BuildWorkspace[];
  activeWorkspace: BuildWorkspace | null;
  activeWorkspaceId: string | null;
  setActiveWorkspaceId: (id: string | null) => void;
  loading: boolean;
  error: Error | null;
  refresh: () => void;
  switcherOpen: boolean;
  setSwitcherOpen: (open: boolean) => void;
  requestOpenSwitcher: () => void;
  manageRequest: number;
  requestManageWorkspace: () => void;
  projectStateRequest: number;
  requestProjectState: () => void;
}

export const WorkspaceContext = createContext<WorkspaceContextValue | null>(null);

export function useWorkspace(): WorkspaceContextValue {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error("useWorkspace must be used inside WorkspaceProvider");
  }
  return ctx;
}
