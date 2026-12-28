import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { KernelPanel } from "./KernelPanel";
import { I18nCtx } from "../i18n/context";
import { translate } from "../i18n";
import type { KernelStatus } from "../api/kernel";

const fixture = vi.hoisted(() => ({
  status: null as KernelStatus | null,
}));

vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-query")>();
  return {
    ...actual,
    useQuery: () => ({ data: fixture.status, isLoading: false, isError: false, refetch: vi.fn() }),
    useMutation: () => ({ mutate: vi.fn(), isPending: false }),
  };
});

function renderKernel(status: KernelStatus) {
  fixture.status = status;
  const client = new QueryClient();
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (key, vars) => translate("zh-CN", key, vars),
        }}
      >
        <KernelPanel />
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

const base: KernelStatus = {
  active_version: "0.3.0-rc.2",
  locked_version: "0.3.0-rc.2",
  previous_version: null,
  runtime_dir: "/tmp/dsh/runtimes/0.3.0-rc.2",
  runtime_bin: "/tmp/dsh/runtimes/0.3.0-rc.2/node_modules/.bin/dsh",
  runtime_present: true,
  installed: [{ version: "0.3.0-rc.2", active: true, validated: false }],
  latest_version: "0.4.0-rc.1",
  available_versions: ["0.4.0-rc.1", "0.3.0-rc.2"],
  update_available: true,
  auto_update: false,
  last_checked_at: "2026-12-28T00:00:00+00:00",
  last_check_error: null,
  operation: null,
  last_update: null,
};

afterEach(() => {
  fixture.status = null;
});

describe("KernelPanel", () => {
  it("shows current/latest versions, manual update and rollback controls", () => {
    const html = renderKernel({
      ...base,
      previous_version: "0.3.0-rc.1",
      installed: [
        { version: "0.3.0-rc.2", active: true, validated: false },
        { version: "0.3.0-rc.1", active: false, validated: true },
      ],
      last_update: {
        status: "failed",
        version: "0.4.0-rc.1",
        previous: "0.3.0-rc.2",
        at: "2026-12-28T00:00:00+00:00",
        error: "selfcheck failed",
      },
    });
    expect(html).toContain("Agent 内核（dsh）");
    expect(html).toContain("v0.3.0-rc.2");
    expect(html).toContain("v0.4.0-rc.1");
    expect(html).toContain("有可用更新");
    expect(html).toContain("更新到 v0.4.0-rc.1");
    expect(html).toContain("安装并切换");
    expect(html).toContain("回滚到 v0.3.0-rc.1");
    expect(html).toContain("自动更新内核");
    expect(html).toContain("selfcheck failed");
  });

  it("shows operation phase while kernel update is running", () => {
    const html = renderKernel({
      ...base,
      update_available: false,
      operation: {
        kind: "update",
        version: "0.4.0-rc.1",
        phase: "validating",
        started_at: "2026-12-28T00:00:00+00:00",
      },
      auto_update: true,
    });
    expect(html).toContain("运行接入自检 v0.4.0-rc.1");
    expect(html).toContain("已是最新");
  });
});
