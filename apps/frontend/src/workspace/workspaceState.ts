/** 纯函数：workspace 选择与 URL 参数同步规则（无 React 依赖，便于单测）。 */

export interface WorkspaceRef {
  id: string;
}

/**
 * 当前活跃 workspace：URL `?workspace=`（兼容旧 `?project_id=`）> 本地最近选择 > 首个可见 workspace。
 * URL/localStorage 指向不存在或已归档的 workspace 时稳定回退，不保留悬空 id。
 */
export function resolveActiveWorkspaceId(args: {
  urlWorkspace: string | null;
  storedId: string | null;
  workspaces: WorkspaceRef[];
}): string | null {
  const ids = new Set(args.workspaces.map((item) => item.id));
  if (args.urlWorkspace && ids.has(args.urlWorkspace)) return args.urlWorkspace;
  if (args.storedId && ids.has(args.storedId)) return args.storedId;
  return args.workspaces[0]?.id ?? null;
}

/** 用户主动切换 workspace：写 URL 参数并清理上一个 workspace 的 PA 会话上下文。 */
export function buildWorkspaceSwitchSearchParams(
  current: URLSearchParams,
  id: string | null,
): URLSearchParams {
  const next = new URLSearchParams(current);
  next.delete("project_id");
  if (id) next.set("workspace", id);
  else next.delete("workspace");
  // panel/draft/task 都属于某个 workspace 下的会话上下文，不跨 workspace 残留。
  next.delete("panel");
  next.delete("draft");
  next.delete("task");
  if (next.has("thread")) next.set("thread", "new");
  return next;
}

/**
 * URL 中已有 workspace 参数时的规范化：
 * - 旧 `project_id` 迁成 `workspace`
 * - 无效/归档 id 改成解析后的活跃 id（无可用 workspace 时删除参数）
 * 返回 null 表示无需改写；没有 workspace 参数时不强行加参数。
 */
export function buildCanonicalWorkspaceSearchParams(
  current: URLSearchParams,
  activeId: string | null,
): URLSearchParams | null {
  const hasWorkspace = current.has("workspace");
  const hasProjectId = current.has("project_id");
  if (!hasWorkspace && !hasProjectId) return null;
  const currentId = current.get("workspace") || current.get("project_id");
  if (currentId === activeId && !hasProjectId) return null;
  const next = new URLSearchParams(current);
  next.delete("project_id");
  if (activeId) next.set("workspace", activeId);
  else next.delete("workspace");
  return next;
}

/** 旧项目工作台链接 `/dashboard/workbench?project_id=<id>` 的兼容目标。 */
export function legacyWorkbenchRedirect(searchParams: URLSearchParams): string | null {
  const projectId = searchParams.get("project_id")?.trim();
  if (!projectId) return null;
  const next = new URLSearchParams();
  next.set("workspace", projectId);
  next.set("panel", "project");
  return `/amy?${next.toString()}`;
}
