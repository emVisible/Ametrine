import type { BuildWorkspace } from "../api/build";

export function basenameOfPath(path: string): string {
  const parts = path.replaceAll("\\", "/").split("/").filter(Boolean);
  return parts[parts.length - 1] || path;
}

export function filterWorkspaces(
  workspaces: BuildWorkspace[],
  query: string,
): BuildWorkspace[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return workspaces;
  return workspaces.filter(
    (item) =>
      item.name.toLowerCase().includes(needle) ||
      (item.root_path || item.path || "").toLowerCase().includes(needle),
  );
}

export function accessLabelKey(ws: BuildWorkspace | null): string {
  if (!ws) return "";
  if (ws.access === "owner") return "workspace.accessOwner";
  if (ws.access === "manage") return "workspace.accessManage";
  if (ws.access === "write") return "workspace.accessWrite";
  return "workspace.accessRead";
}

