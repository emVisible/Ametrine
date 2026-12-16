// src/utils/buildFiles.ts
// 文件树与 Git 状态的前端纯展示逻辑。
import type { BuildGitFile, BuildTreeNode } from "../api/build";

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
