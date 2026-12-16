import { describe, expect, it } from "vitest";
import type { BuildWorkspace } from "../api/build";
import {
  capabilitySummary,
  chooseActiveWorkspace,
  formatProjectRoots,
  isPathWithinRoot,
  normalizePath,
} from "./buildProjects";

const workspace = (id: string): BuildWorkspace => ({
  id,
  name: id,
  path: `/tmp/${id}`,
  root_path: `/tmp/${id}`,
  slug: id,
  status: "active",
  capabilities: {
    network: { mode: "off", hosts: [] },
    extra_read_roots: [],
    git: { enabled: false, provider: "github", scopes: [] },
    write: true,
  },
  created_at: "",
  updated_at: "",
});

describe("project path helpers", () => {
  it("normalizes trailing slashes and dot segments", () => {
    expect(normalizePath("/Users/me/Self/repo/")).toBe("/Users/me/Self/repo");
    expect(normalizePath("/Users/me/Self/./repo")).toBe("/Users/me/Self/repo");
    expect(normalizePath("  ")).toBe("");
  });

  it("only accepts a path strictly below an allowed root", () => {
    expect(isPathWithinRoot("/Users/me/Self/repo", "/Users/me/Self")).toBe(true);
    expect(isPathWithinRoot("/Users/me/Self/repo/sub", "/Users/me/Self")).toBe(true);
    // 白名单根本身不能当项目
    expect(isPathWithinRoot("/Users/me/Self", "/Users/me/Self")).toBe(false);
    // 前缀相同但不是子目录
    expect(isPathWithinRoot("/Users/me/Selfish/repo", "/Users/me/Self")).toBe(false);
  });
});

describe("workspace selection", () => {
  it("prefers the active session's workspace, then manual selection, then first", () => {
    const rows = [workspace("a"), workspace("b")];
    expect(chooseActiveWorkspace(rows, "b", "a")?.id).toBe("b");
    expect(chooseActiveWorkspace(rows, "missing", "b")?.id).toBe("b");
    expect(chooseActiveWorkspace(rows, null, null)?.id).toBe("a");
    expect(chooseActiveWorkspace([], "a", "b")).toBeUndefined();
  });

  it("formats roots and capability summaries for the header", () => {
    expect(formatProjectRoots([])).toBe("—");
    expect(formatProjectRoots(["/a", "/b"])).toBe("/a · /b");
    expect(
      capabilitySummary({
        network: { mode: "allowlist", hosts: ["registry.npmjs.org"] },
        extra_read_roots: ["/Users/me/Self/shared"],
        git: { enabled: true, provider: "github", scopes: [] },
        write: false,
      }),
    ).toBe("read-only · net: registry.npmjs.org · git: github · extra: 1");
    expect(capabilitySummary(undefined)).toBe("—");
  });
});
