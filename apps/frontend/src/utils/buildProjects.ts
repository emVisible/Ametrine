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
