import { describe, expect, it } from "vitest";
import type { BuildWorkspace } from "../api/build";
import {
  applyPresetToForm,
  buildCapabilityPayload,
  capabilityFormFrom,
  capabilitySummary,
  chooseActiveWorkspace,
  effectiveCapabilities,
  filterWorkspaces,
  formatProjectRoots,
  isPathWithinRoot,
  normalizePath,
  presetFromForm,
} from "./buildProjects";

const workspace = (id: string): BuildWorkspace => ({
  id,
  name: id,
  path: `/tmp/${id}`,
  root_path: `/tmp/${id}`,
  slug: id,
  status: "active",
  capabilities: { permission: "workspace-write" },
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
    expect(isPathWithinRoot("/Users/me/Self", "/Users/me/Self")).toBe(false);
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

  it("filters projects by name or path and keeps all rows for a blank query", () => {
    const rows = [
      { ...workspace("a"), name: "Ametrine", root_path: "/Users/me/Self/Ametrine" },
      { ...workspace("b"), name: "Docs", root_path: "/Users/me/Self/Stoa/docs" },
    ];
    expect(filterWorkspaces(rows, "").map((row) => row.id)).toEqual(["a", "b"]);
    expect(filterWorkspaces(rows, "  ametrine ").map((row) => row.id)).toEqual(["a"]);
    expect(filterWorkspaces(rows, "stoa").map((row) => row.id)).toEqual(["b"]);
    expect(filterWorkspaces(rows, "missing")).toEqual([]);
  });

  it("formats roots and native permission summaries", () => {
    expect(formatProjectRoots([])).toBe("—");
    expect(formatProjectRoots(["/a", "/b"])).toBe("/a · /b");
    expect(capabilitySummary({ permission: "danger-full-access" })).toBe("danger-full-access");
    expect(capabilitySummary(undefined)).toBe("workspace-write");
  });
});

describe("dsh native permission presets", () => {
  it("maps forms and payloads to permission only", () => {
    const base = capabilityFormFrom(undefined);
    expect(base.permission).toBe("workspace-write");
    expect(buildCapabilityPayload({ permission: "read-only" })).toEqual({
      permission: "read-only",
    });
    expect(presetFromForm({ permission: "danger-full-access" })).toBe("danger-full-access");
    expect(applyPresetToForm(base, "read-only")).toEqual({ permission: "read-only" });
  });

  it("migrates legacy capability shapes to native presets", () => {
    expect(capabilityFormFrom({ write: false }).permission).toBe("read-only");
    expect(capabilityFormFrom({ host_access: true }).permission).toBe("danger-full-access");
    expect(
      capabilityFormFrom({
        network: { mode: "allowlist", hosts: ["github.com"] },
        extra_read_roots: [],
        git: { enabled: false, provider: "github", scopes: [] },
        write: true,
      }).permission,
    ).toBe("workspace-write");
  });

  it("merges session overrides onto project permissions", () => {
    expect(effectiveCapabilities({ permission: "workspace-write" }, null)).toEqual({
      permission: "workspace-write",
    });
    expect(
      effectiveCapabilities({ permission: "workspace-write" }, { permission: "danger-full-access" }),
    ).toEqual({ permission: "danger-full-access" });
    // 旧版 network-only 会话覆盖不再影响权限
    expect(
      effectiveCapabilities(
        { permission: "workspace-write" },
        { network: { mode: "full", hosts: [] } },
      ),
    ).toEqual({ permission: "workspace-write" });
  });
});
