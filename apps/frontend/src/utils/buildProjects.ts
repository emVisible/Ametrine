// src/utils/buildProjects.ts
// Build 项目/能力的纯判断，集中在这里才有单测可钉。
import type { BuildCapabilities, BuildWorkspace } from "../api/build";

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

export function filterWorkspaces(
  workspaces: BuildWorkspace[],
  query: string,
): BuildWorkspace[] {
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

export interface CapabilityForm {
  mode: "off" | "allowlist" | "full";
  hostsText: string;
  extraRootsText: string;
  write: boolean;
  gitEnabled: boolean;
  gitScopesText: string;
}

export function toNetworkMode(value: unknown): CapabilityForm["mode"] {
  return value === "allowlist" || value === "full" ? value : "off";
}

export function parseLineList(text: string): string[] {
  return text
    .split(/[\n,]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function capabilityFormFrom(caps: BuildCapabilities | undefined): CapabilityForm {
  const network = caps?.network ?? { mode: "off", hosts: [] };
  const git = caps?.git ?? { enabled: false, provider: "github", scopes: [] };
  return {
    mode: toNetworkMode(network.mode),
    hostsText: (network.hosts ?? []).join("\n"),
    extraRootsText: (caps?.extra_read_roots ?? []).join("\n"),
    write: caps?.write ?? true,
    gitEnabled: Boolean(git.enabled),
    gitScopesText: (git.scopes ?? []).join(", "),
  };
}

export function buildCapabilityPayload(
  form: CapabilityForm,
): Partial<BuildCapabilities> {
  return {
    network: {
      mode: form.mode,
      hosts: parseLineList(form.hostsText).map((h) => h.toLowerCase()),
    },
    extra_read_roots: parseLineList(form.extraRootsText),
    git: {
      enabled: form.gitEnabled,
      provider: "github",
      scopes: parseLineList(form.gitScopesText),
    },
    write: form.write,
  };
}

export function capabilitySummary(
  caps: BuildCapabilities | Partial<BuildCapabilities> | undefined,
): string {
  if (!caps) return "—";
  const bits: string[] = [];
  bits.push(caps.write ? "write" : "read-only");
  if (caps.network?.mode === "full") {
    bits.push("net: full");
  } else if (caps.network?.mode === "allowlist" && (caps.network.hosts?.length ?? 0) > 0) {
    bits.push(`net: ${caps.network.hosts.join(", ")}`);
  } else {
    bits.push("net: off");
  }
  if (caps.git?.enabled) bits.push(`git: ${caps.git.provider}`);
  const extraRoots = caps.extra_read_roots ?? [];
  if (extraRoots.length > 0) {
    bits.push(`extra: ${extraRoots.length}`);
  }
  return bits.join(" · ");
}


export type PermissionPreset = "offline" | "standard" | "full" | "custom";

/** 标准联网预设：GitHub + 常用包源，够日常开发且保持最小 allowlist。 */
export const STANDARD_DEV_HOSTS = [
  "github.com",
  "api.github.com",
  "codeload.github.com",
  "raw.githubusercontent.com",
  "objects.githubusercontent.com",
  "registry.npmjs.org",
  "registry.yarnpkg.com",
  "npmjs.org",
  "pypi.org",
  "files.pythonhosted.org",
  "crates.io",
  "index.crates.io",
  "static.crates.io",
  "proxy.golang.org",
  "sum.golang.org",
] as const;

export function presetFromForm(form: CapabilityForm): PermissionPreset {
  if (!form.write) return "custom";
  if (form.mode === "off" && !form.gitEnabled) return "offline";
  if (form.mode === "full" && form.gitEnabled) return "full";
  if (form.mode === "allowlist" && form.gitEnabled) {
    const hosts = [...new Set(parseLineList(form.hostsText).map((h) => h.toLowerCase()))].sort();
    const standard = [...STANDARD_DEV_HOSTS].sort();
    if (hosts.length === standard.length && hosts.every((h, i) => h === standard[i])) {
      return "standard";
    }
  }
  return "custom";
}

export function applyPresetToForm(
  form: CapabilityForm,
  preset: PermissionPreset,
): CapabilityForm {
  if (preset === "offline") {
    return { ...form, mode: "off", hostsText: "", gitEnabled: false, write: true };
  }
  if (preset === "standard") {
    return {
      ...form,
      mode: "allowlist",
      hostsText: STANDARD_DEV_HOSTS.join("\n"),
      gitEnabled: true,
      write: true,
    };
  }
  if (preset === "full") {
    return { ...form, mode: "full", hostsText: "", gitEnabled: true, write: true };
  }
  return form;
}

export function defaultCapabilities(): BuildCapabilities {
  return {
    network: { mode: "off", hosts: [] },
    extra_read_roots: [],
    git: { enabled: false, provider: "github", scopes: [] },
    write: true,
  };
}

/** 与后端 effective_capabilities 同样的 partial 覆盖语义。 */
export function effectiveCapabilities(
  project: BuildCapabilities | undefined,
  override: Partial<BuildCapabilities> | null | undefined,
): BuildCapabilities {
  const base = project
    ? {
        network: {
          mode: toNetworkMode(project.network?.mode),
          hosts: [...(project.network?.hosts ?? [])],
        },
        extra_read_roots: [...(project.extra_read_roots ?? [])],
        git: {
          enabled: Boolean(project.git?.enabled),
          provider: project.git?.provider || "github",
          scopes: [...(project.git?.scopes ?? [])],
        },
        write: project.write ?? true,
      }
    : defaultCapabilities();
  if (!override || Object.keys(override).length === 0) return base;
  const next: BuildCapabilities = {
    network: { ...base.network, hosts: [...base.network.hosts] },
    extra_read_roots: [...base.extra_read_roots],
    git: { ...base.git, scopes: [...base.git.scopes] },
    write: base.write,
  };
  if (override.network) {
    next.network = {
      mode: toNetworkMode(override.network.mode ?? base.network.mode),
      hosts: override.network.hosts ? [...override.network.hosts] : [...base.network.hosts],
    };
  }
  if (override.extra_read_roots) next.extra_read_roots = [...override.extra_read_roots];
  if (override.git) {
    next.git = {
      enabled: override.git.enabled ?? base.git.enabled,
      provider: override.git.provider ?? base.git.provider,
      scopes: override.git.scopes ? [...override.git.scopes] : [...base.git.scopes],
    };
  }
  if (typeof override.write === "boolean") next.write = override.write;
  return next;
}
