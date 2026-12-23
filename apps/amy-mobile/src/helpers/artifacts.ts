import type { MobileArtifact } from "../api/contracts";

export function formatArtifactSize(bytes: number | null | undefined): string {
  const value = Math.max(0, Number(bytes) || 0);
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(value < 10240 ? 1 : 0)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

export function artifactTitle(artifact: Pick<MobileArtifact, "title" | "path">): string {
  const title = (artifact.title || "").trim();
  if (title) return title;
  const parts = (artifact.path || "").split("/").filter(Boolean);
  return parts[parts.length - 1] || "artifact";
}
