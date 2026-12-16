// src/utils/buildFiles.test.ts
import { describe, expect, it } from "vitest";
import {
  flattenTree,
  formatBytes,
  gitFileLabel,
  gitStatusTone,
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
});
