// Build 项目/权限的纯判断，集中在这里才有单测可钉。
import type {
  BuildCapabilities,
  BuildPermissionMode,
  BuildWorkspace,
} from "../api/build";

export const BUILD_PERMISSION_MODES: readonly BuildPermissionMode[] = [
  "read-only",
  "workspace-write",
  "danger-full-access",
] as const;

export const DEFAULT_PERMISSION: BuildPermissionMode = "workspace-write";

export function formatProjectRoots(roots: string[]): string {
  return roots.length ? roots.join(" · ") : "—";
}

/** UI 侧的路径白名单提示：只做词法判断，最终仍由后端 resolve 后裁决。 */
export function isPathWithinRoot(path: string, root: string): boolean {
  const cleanPath = normalizePath(path);
  const cleanRoot = normalizePath(root);
  if (!cleanPath || !cleanRoot) return false;
  if (cleanPath === cleanRoot) return false;
  return cleanPath.startsWith(cleanRoot.endsWith("/") ? cleanRoot : `${cleanRoot}/`);
}

export function normalizePath(value: string): string {
  const trimmed = value.trim().replace(/\/+$/, "");
  if (!trimmed) return "";
  const absolute = trimmed.startsWith("/");
  const parts: string[] = [];
  for (const part of trimmed.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      parts.pop();
      continue;
    }
    parts.push(part);
  }
  return `${absolute ? "/" : ""}${parts.join("/")}`;
}

export function filterWorkspaces(workspaces: BuildWorkspace[], query: string): BuildWorkspace[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return workspaces;
  return workspaces.filter((item) =>
    `${item.name} ${item.root_path || item.path}`.toLowerCase().includes(needle),
  );
}

export function chooseActiveWorkspace(
  workspaces: BuildWorkspace[],
  activeWorkspaceId?: string | null,
  selectedId?: string | null,
): BuildWorkspace | undefined {
  if (activeWorkspaceId) {
    const active = workspaces.find((w) => w.id === activeWorkspaceId);
    if (active) return active;
  }
  if (selectedId) {
    const selected = workspaces.find((w) => w.id === selectedId);
    if (selected) return selected;
  }
  return workspaces[0];
}

/** 兼容旧项目 JSON：host_access / write 映射到 dsh 原生 permission preset。 */
export function normalizePermission(
  caps?: Partial<BuildCapabilities> | null,
): BuildPermissionMode {
  const raw = caps?.permission;
  if (raw === "read-only" || raw === "workspace-write" || raw === "danger-full-access") {
    return raw;
  }
  if (caps?.host_access === true) return "danger-full-access";
  if (caps?.write === false) return "read-only";
  return DEFAULT_PERMISSION;
}

export interface CapabilityForm {
  permission: BuildPermissionMode;
}

export type PermissionPreset = BuildPermissionMode;

export function capabilityFormFrom(caps: Partial<BuildCapabilities> | undefined): CapabilityForm {
  return { permission: normalizePermission(caps) };
}

export function buildCapabilityPayload(form: CapabilityForm): Partial<BuildCapabilities> {
  return { permission: normalizePermission(form) };
}

export function presetFromForm(form: CapabilityForm): PermissionPreset {
  return normalizePermission(form);
}

export function applyPresetToForm(
  _form: CapabilityForm,
  preset: PermissionPreset,
): CapabilityForm {
  return { permission: normalizePermission({ permission: preset }) };
}

export function capabilitySummary(caps: Partial<BuildCapabilities> | undefined): string {
  return normalizePermission(caps);
}

/** 与后端 effective_capabilities 相同的 override 语义。 */
export function effectiveCapabilities(
  project: Partial<BuildCapabilities> | undefined,
  override: Partial<BuildCapabilities> | null | undefined,
): BuildCapabilities {
  const base = normalizePermission(project);
  const permission = override?.permission
    ? normalizePermission(override)
    : base;
  return { permission };
}
