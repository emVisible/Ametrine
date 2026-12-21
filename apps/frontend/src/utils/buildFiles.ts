// src/utils/buildFiles.ts
// 文件树与 Git 状态的前端纯展示逻辑。
import type { BuildGitFile, BuildTreeNode } from "../api/build";
import type { MsgKey } from "../i18n";

/** 版本快照原因 → 文案键（未知原因不隐藏，显示通用「快照」）。 */
export function artifactVersionReasonKey(reason: string): MsgKey {
  if (reason === "pre_edit") return "build.versionReasonPreEdit";
  if (reason === "pre_restore") return "build.versionReasonPreRestore";
  if (reason === "pre_delete") return "build.versionReasonPreDelete";
  return "build.versionReasonUnknown";
}

export interface FlatTreeNode {
  node: BuildTreeNode;
  depth: number;
}

export function flattenTree(nodes: BuildTreeNode[], depth = 0): FlatTreeNode[] {
  const out: FlatTreeNode[] = [];
  for (const node of nodes) {
    out.push({ node, depth });
    if (node.kind === "dir" && node.children?.length) {
      out.push(...flattenTree(node.children, depth + 1));
    }
  }
  return out;
}

export function gitStatusTone(status: string): "success" | "warning" | "danger" | "neutral" {
  if (status.includes("?")) return "warning";
  if (status.includes("D")) return "danger";
  if (status.includes("A")) return "success";
  if (status.includes("M") || status.includes("R")) return "warning";
  return "neutral";
}

export function gitFileLabel(file: BuildGitFile): string {
  return `${file.status} ${file.path}`;
}

export function formatBytes(size: number | undefined): string {
  if (size == null) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export interface WorkspaceFileLink {
  path: string;
  isDirectory: boolean;
}

/**
 * 把对话 Markdown 里的本机文件链接解析为当前工作区内的相对路径。
 * 只接受当前项目根内的路径；外链/其他本机路径返回 null，维持普通链接行为。
 */
export function resolveWorkspaceFileLink(
  rootPath: string | null | undefined,
  href: string | null | undefined,
): WorkspaceFileLink | null {
  if (!rootPath || !href) return null;
  let raw = href.trim();
  if (!raw || raw.startsWith("#") || raw.startsWith("?")) return null;
  if (raw.startsWith("file://")) {
    try {
      const parsed = new URL(raw);
      if (parsed.host && parsed.host !== "localhost") return null;
      raw = parsed.pathname;
    } catch {
      return null;
    }
  } else {
    if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(raw)) return null;
    raw = raw.replace(/^<|>$/g, "").split(/[?#]/, 1)[0] ?? raw;
  }
  if (!raw) return null;
  if (raw.includes("%")) {
    try {
      raw = decodeURIComponent(raw);
    } catch {
      /* 保留字面量，按普通路径继续比对 */
    }
  }
  raw = raw.replace(/\\/g, "/");
  const root = rootPath.trim().replace(/\\/g, "/").replace(/\/+$/, "");
  if (!root) return null;
  let candidate: string;
  if (raw.startsWith("/")) {
    if (raw === root || raw === `${root}/`) candidate = "";
    else if (raw.startsWith(`${root}/`)) candidate = raw.slice(root.length + 1);
    else return null;
  } else {
    const fileLike =
      /(^|\/)\.{1,2}\//.test(raw) || /[^/]+\.[A-Za-z0-9_-]{1,12}\/?$/.test(raw);
    if (!fileLike) return null;
    candidate = raw;
  }
  const parts: string[] = [];
  for (const part of candidate.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (!parts.length) return null;
      parts.pop();
      continue;
    }
    parts.push(part);
  }
  const path = parts.join("/");
  if (!path) return { path: "", isDirectory: true };
  return { path, isDirectory: raw.endsWith("/") };
}
