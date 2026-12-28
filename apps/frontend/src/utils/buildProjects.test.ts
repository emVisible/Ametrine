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
  parseLineList,
  presetFromForm,
  STANDARD_DEV_HOSTS,
  toNetworkMode,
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
    expect(
      capabilitySummary({
        network: { mode: "full", hosts: [] },
        extra_read_roots: [],
        git: { enabled: false, provider: "github", scopes: [] },
        write: true,
      }),
    ).toBe("write · net: full");
  });
});

describe("capability form payload", () => {
  it("parses hosts/roots/scopes and builds a full payload", () => {
    expect(parseLineList("a.example.com\n\nb.example.com:8443, c.example.com")).toEqual([
      "a.example.com",
      "b.example.com:8443",
      "c.example.com",
    ]);
    const payload = buildCapabilityPayload({
      mode: "allowlist",
      hostsText: "Registry.NPMJS.org\n*.github.com",
      extraRootsText: "/Users/me/Self/shared\n/tmp/x",
      write: false,
      gitEnabled: true,
      gitScopesText: "repo, read:org",
    });
    expect(payload.network).toEqual({
      mode: "allowlist",
      hosts: ["registry.npmjs.org", "*.github.com"],
    });
    expect(payload.extra_read_roots).toEqual(["/Users/me/Self/shared", "/tmp/x"]);
    expect(payload.git).toEqual({
      enabled: true,
      provider: "github",
      scopes: ["repo", "read:org"],
    });
    expect(payload.write).toBe(false);
  });

  it("round-trips existing capabilities into form state", () => {
    const form = capabilityFormFrom({
      network: { mode: "allowlist", hosts: ["registry.npmjs.org"] },
      extra_read_roots: ["/tmp/x"],
      git: { enabled: true, provider: "github", scopes: ["repo"] },
      write: true,
    });
    expect(form.mode).toBe("allowlist");
    expect(form.hostsText).toBe("registry.npmjs.org");
    expect(form.extraRootsText).toBe("/tmp/x");
    expect(form.gitEnabled).toBe(true);
    expect(form.write).toBe(true);
  });

  it("supports full network mode and normalizes unknown modes to off", () => {
    expect(toNetworkMode("full")).toBe("full");
    expect(toNetworkMode("allowlist")).toBe("allowlist");
    expect(toNetworkMode("off")).toBe("off");
    expect(toNetworkMode("raw")).toBe("off");

    const form = capabilityFormFrom({
      network: { mode: "full", hosts: [] },
      extra_read_roots: [],
      git: { enabled: false, provider: "github", scopes: [] },
      write: true,
    });
    expect(form.mode).toBe("full");
    const payload = buildCapabilityPayload(form);
    expect(payload.network).toEqual({ mode: "full", hosts: [] });
  });
});

describe("permission presets and effective capabilities", () => {
  it("maps forms to presets and applies standard dev defaults", () => {
    const base = capabilityFormFrom(undefined);
    expect(presetFromForm(base)).toBe("offline");
    expect(STANDARD_DEV_HOSTS).toContain("github.com");
    expect(STANDARD_DEV_HOSTS).toContain("registry.npmjs.org");

    const standard = applyPresetToForm(base, "standard");
    expect(standard.mode).toBe("allowlist");
    expect(standard.gitEnabled).toBe(true);
    expect(standard.hostsText.split("\n")).toContain("github.com");
    expect(presetFromForm(standard)).toBe("standard");

    const full = applyPresetToForm(standard, "full");
    expect(full.mode).toBe("full");
    expect(full.gitEnabled).toBe(true);
    expect(presetFromForm(full)).toBe("full");
    expect(presetFromForm({ ...full, write: false })).toBe("custom");
    expect(presetFromForm({ ...standard, extraRootsText: "/tmp/x" })).toBe("standard");
    expect(presetFromForm({ ...standard, hostsText: "github.com" })).toBe("custom");

    const offline = applyPresetToForm(full, "offline");
    expect(offline.mode).toBe("off");
    expect(offline.gitEnabled).toBe(false);
    expect(offline.write).toBe(true);
  });

  it("merges session overrides onto project capabilities like the backend", () => {
    const project = {
      network: { mode: "allowlist" as const, hosts: ["github.com", "registry.npmjs.org"] },
      extra_read_roots: ["/tmp/shared"],
      git: { enabled: true, provider: "github", scopes: ["repo"] },
      write: true,
    };
    const effective = effectiveCapabilities(project, {
      network: { mode: "full", hosts: [] },
    });
    expect(effective.network).toEqual({ mode: "full", hosts: [] });
    expect(effective.git.enabled).toBe(true);
    expect(effective.write).toBe(true);

    const off = effectiveCapabilities(project, {
      network: { mode: "off", hosts: [] },
      git: { enabled: false, provider: "github", scopes: [] },
    });
    expect(off.network.mode).toBe("off");
    expect(off.git.enabled).toBe(false);
    expect(effectiveCapabilities(project, null)).toEqual(project);
  });
});
