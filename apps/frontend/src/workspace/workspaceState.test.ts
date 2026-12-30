import { describe, expect, it } from "vitest";
import {
  buildCanonicalWorkspaceSearchParams,
  buildWorkspaceSwitchSearchParams,
  legacyWorkbenchRedirect,
  resolveActiveWorkspaceId,
} from "./workspaceState";

describe("resolveActiveWorkspaceId", () => {
  const workspaces = [{ id: "w1" }, { id: "w2" }];

  it("prefers valid URL workspace, then stored, then first visible", () => {
    expect(resolveActiveWorkspaceId({ urlWorkspace: "w2", storedId: "w1", workspaces })).toBe("w2");
    expect(resolveActiveWorkspaceId({ urlWorkspace: null, storedId: "w2", workspaces })).toBe("w2");
    expect(resolveActiveWorkspaceId({ urlWorkspace: null, storedId: null, workspaces })).toBe("w1");
  });

  it("falls back stably when URL or stored workspace is invalid or archived", () => {
    expect(resolveActiveWorkspaceId({ urlWorkspace: "deleted", storedId: "w2", workspaces })).toBe("w2");
    expect(resolveActiveWorkspaceId({ urlWorkspace: "deleted", storedId: "archived", workspaces })).toBe("w1");
    expect(resolveActiveWorkspaceId({ urlWorkspace: "w2", storedId: null, workspaces: [] })).toBeNull();
  });
});

describe("buildWorkspaceSwitchSearchParams", () => {
  it("sets workspace and clears PA thread/panel/draft/task context", () => {
    const current = new URLSearchParams(
      "workspace=old&thread=t1&panel=project&draft=hello&task=task-1&tab=memory",
    );
    const next = buildWorkspaceSwitchSearchParams(current, "new-id");
    expect(next.get("workspace")).toBe("new-id");
    expect(next.get("thread")).toBe("new");
    expect(next.get("tab")).toBe("memory");
    expect(next.has("panel")).toBe(false);
    expect(next.has("draft")).toBe(false);
    expect(next.has("task")).toBe(false);
    expect(next.has("project_id")).toBe(false);
  });

  it("does not invent thread when absent and removes workspace when null", () => {
    const next = buildWorkspaceSwitchSearchParams(new URLSearchParams("project_id=old"), null);
    expect(next.has("workspace")).toBe(false);
    expect(next.has("project_id")).toBe(false);
    expect(next.has("thread")).toBe(false);
  });
});

describe("buildCanonicalWorkspaceSearchParams", () => {
  it("leaves routes without workspace params untouched", () => {
    expect(buildCanonicalWorkspaceSearchParams(new URLSearchParams("tab=memory"), "w1")).toBeNull();
  });

  it("migrates legacy project_id and rewrites invalid/archived ids", () => {
    const migrated = buildCanonicalWorkspaceSearchParams(
      new URLSearchParams("project_id=w1&tab=memory"),
      "w1",
    );
    expect(migrated?.get("workspace")).toBe("w1");
    expect(migrated?.has("project_id")).toBe(false);
    expect(migrated?.get("tab")).toBe("memory");

    const canonical = buildCanonicalWorkspaceSearchParams(
      new URLSearchParams("workspace=archived"),
      "w2",
    );
    expect(canonical?.get("workspace")).toBe("w2");

    const cleared = buildCanonicalWorkspaceSearchParams(
      new URLSearchParams("workspace=archived&tab=memory"),
      null,
    );
    expect(cleared?.has("workspace")).toBe(false);

    expect(
      buildCanonicalWorkspaceSearchParams(new URLSearchParams("workspace=w1"), "w1"),
    ).toBeNull();
  });
});

describe("legacyWorkbenchRedirect", () => {
  it("redirects old ?project_id= workbench links to the PA project state panel", () => {
    expect(
      legacyWorkbenchRedirect(new URLSearchParams("project_id=ws-1")),
    ).toBe("/amy?workspace=ws-1&panel=project");
    expect(legacyWorkbenchRedirect(new URLSearchParams("project_id=%20%20"))).toBeNull();
    expect(legacyWorkbenchRedirect(new URLSearchParams(""))).toBeNull();
  });
});
