// src/utils/buildFiles.test.ts
import { describe, expect, it } from "vitest";
import {
  artifactVersionReasonKey,
  flattenTree,
  formatBytes,
  gitFileLabel,
  gitStatusTone,
  resolveWorkspaceFileLink,
} from "./buildFiles";

describe("build files utils", () => {
  it("flattens nested directories with depth", () => {
    const tree = flattenTree([
      {
        path: "src",
        name: "src",
        kind: "dir",
        children: [
          { path: "src/app.ts", name: "app.ts", kind: "file", size: 120 },
        ],
      },
      { path: "README.md", name: "README.md", kind: "file", size: 20 },
    ]);
    expect(tree.map((item) => [item.node.path, item.depth])).toEqual([
      ["src", 0],
      ["src/app.ts", 1],
      ["README.md", 0],
    ]);
  });

  it("maps git status to tone/label and formats byte sizes", () => {
    expect(gitStatusTone("?")).toBe("warning");
    expect(gitStatusTone("D")).toBe("danger");
    expect(gitStatusTone("A")).toBe("success");
    expect(gitStatusTone("M")).toBe("warning");
    expect(gitStatusTone("!")).toBe("neutral");
    expect(gitFileLabel({ status: "M", path: "src/a.ts" })).toBe("M src/a.ts");
    expect(formatBytes(undefined)).toBe("");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(2048)).toBe("2.0 KB");
  });

  it("resolves conversation file links only inside the active workspace", () => {
    const root = "/Users/thawn/.ametrine/build/workspaces/u1/default";
    expect(resolveWorkspaceFileLink(root, `${root}/article.md`)).toEqual({
      path: "article.md",
      isDirectory: false,
    });
    expect(resolveWorkspaceFileLink(root, `${root}/%E7%AE%80%E6%98%93QA.md`)).toEqual({
      path: "简易QA.md",
      isDirectory: false,
    });
    expect(resolveWorkspaceFileLink(root, `${root}/code-practices/`)).toEqual({
      path: "code-practices",
      isDirectory: true,
    });
    expect(resolveWorkspaceFileLink(root, `file://${root}/docs/notes.md`)).toEqual({
      path: "docs/notes.md",
      isDirectory: false,
    });
    expect(resolveWorkspaceFileLink(root, "docs/notes.md")).toEqual({
      path: "docs/notes.md",
      isDirectory: false,
    });
    expect(resolveWorkspaceFileLink(root, "../outside.md")).toBeNull();
    expect(resolveWorkspaceFileLink(root, `${root}/../outside.md`)).toBeNull();
    expect(resolveWorkspaceFileLink(root, `${root}2/article.md`)).toBeNull();
    expect(resolveWorkspaceFileLink(root, "/etc/passwd")).toBeNull();
    expect(resolveWorkspaceFileLink(root, "https://example.com/a.md")).toBeNull();
    expect(resolveWorkspaceFileLink(undefined, `${root}/article.md`)).toBeNull();
  });

  it("maps artifact version reasons without hiding unknown ones", () => {
    expect(artifactVersionReasonKey("pre_edit")).toBe("build.versionReasonPreEdit");
    expect(artifactVersionReasonKey("pre_restore")).toBe("build.versionReasonPreRestore");
    expect(artifactVersionReasonKey("pre_delete")).toBe("build.versionReasonPreDelete");
    expect(artifactVersionReasonKey("other")).toBe("build.versionReasonUnknown");
  });
});
