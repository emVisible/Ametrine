import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { BuildArtifact, BuildArtifactVersion } from "../../api/build";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { ArtifactTrash, ArtifactVersions } from "./ArtifactVersions";

function wrap(node: React.ReactNode, client?: QueryClient) {
  const qc =
    client ?? new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderToStaticMarkup(
    <QueryClientProvider client={qc}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (path, vars) => translate("zh-CN", path, vars),
        }}
      >
        {node}
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

const artifact: BuildArtifact = {
  id: "a1",
  path: "out.md",
  title: "out.md",
  kind: "markdown",
  size: 12,
  sha256: "abcdef0123456789".repeat(4),
  kb_document_id: null,
  deleted_at: null,
  created_at: "2026-12-21T00:00:00Z",
};

const version: BuildArtifactVersion = {
  id: "v1",
  artifact_id: "a1",
  path: "out.md",
  size: 12,
  sha256: "1234567890abcdef".repeat(4),
  reason: "pre_edit",
  note: "",
  created_by: 1,
  created_at: "2026-12-21T00:00:00Z",
};

describe("ArtifactVersions", () => {
  it("renders version snapshots with reason, hash prefix and restore action", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    client.setQueryData(["build", "artifact-versions", "s1", "a1"], {
      artifact,
      versions: [version],
    });
    const html = wrap(
      <ArtifactVersions sessionId="s1" artifact={artifact} onChanged={() => {}} />,
      client,
    );
    expect(html).toContain("版本历史");
    expect(html).toContain("改动前");
    expect(html).toContain("12345678");
    expect(html).toContain("恢复");
  });

  it("renders the zero-noise empty hint when no snapshots exist", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    client.setQueryData(["build", "artifact-versions", "s1", "a1"], {
      artifact,
      versions: [],
    });
    const html = wrap(
      <ArtifactVersions sessionId="s1" artifact={artifact} onChanged={() => {}} />,
      client,
    );
    expect(html).toContain("还没有历史快照");
    expect(html).not.toContain("恢复");
  });
});

describe("ArtifactTrash", () => {
  it("renders deleted artifacts with restore and permanent delete actions", () => {
    const html = wrap(
      <ArtifactTrash
        sessionId="s1"
        trash={[{ ...artifact, deleted_at: "2026-12-21T01:00:00Z" }]}
        onChanged={() => {}}
      />,
    );
    expect(html).toContain("回收站");
    expect(html).toContain("out.md");
    expect(html).toContain("恢复");
    expect(html).toContain("彻底删除");
  });

  it("renders nothing when the recycle bin is empty", () => {
    const html = wrap(
      <ArtifactTrash sessionId="s1" trash={[]} onChanged={() => {}} />,
    );
    expect(html).toBe("");
  });
});
