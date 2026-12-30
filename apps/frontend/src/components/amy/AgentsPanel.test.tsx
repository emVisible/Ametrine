import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { AgentsPanel } from "./AgentsPanel";

function wrap(client: QueryClient) {
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (path, vars) => translate("zh-CN", path, vars),
        }}
      >
        <AgentsPanel />
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

describe("AgentsPanel", () => {
  it("renders derived agent card, allowed scopes, delegation form and active delegations", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(["agents"], {
      items: [
        {
          id: "amy",
          name: "Amy",
          role: "default",
          status: "active",
          tenant_id: 7,
          allowed_scopes: ["pa:agent", "build:context", "build:project"],
          allowed_audiences: [["build", "runtime"].join(".")],
          max_ttl_seconds: 7200,
          tagline: "",
          color: "rose",
          card_sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
          active_delegations: 1,
          mcp: {
            endpoint: "/api/agents/amy/mcp",
            transport: "http",
            protocol: "jsonrpc-2.0/mcp",
            protocol_version: "2024-11-05",
            tools: [
              { name: "agent_whoami", required_scope: null },
              { name: "read_context", required_scope: "build:context" },
            ],
          },
        },
        {
          id: "lin",
          name: "Lin",
          role: "companion",
          status: "archived",
          tenant_id: 7,
          allowed_scopes: ["pa:agent", "build:context", "build:project"],
          allowed_audiences: [["build", "runtime"].join(".")],
          max_ttl_seconds: 7200,
          tagline: "温柔",
          color: "sky",
          card_sha256: "1111111111111111111111111111111111111111111111111111111111111111",
          active_delegations: 0,
        },
      ],
      total: 2,
    });
    client.setQueryData(["agents", "amy", "delegations", false], {
      items: [
        {
          jti: "jti-1234567890",
          agent_id: "amy",
          audience: ["build", "runtime"].join("."),
          scopes: ["pa:agent", "build:context"],
          act: [
            { type: "instance", id: "7" },
            { type: "agent", id: "amy" },
          ],
          status: "active",
          expires_at: "2026-12-30T10:00:00+00:00",
          session_id: "session-abc123",
          parent_jti: null,
          reason: "夜间整理",
        },
      ],
      total: 1,
    });
    const html = wrap(client);
    expect(html).toContain("代理卡片");
    expect(html).toContain("Amy");
    expect(html).toContain("默认代理");
    expect(html).toContain("活跃委托 1");
    expect(html).toContain("abcdef123456");
    expect(html).toContain("pa:agent");
    expect(html).toContain("签发委托令牌");
    expect(html).toContain("签发委托");
    expect(html).toContain("委托列表");
    expect(html).toContain("jti-1234");
    expect(html).toContain("夜间整理");
    expect(html).toContain("撤销全部");
    expect(html).toContain("MCP 接入");
    expect(html).toContain("/api/agents/amy/mcp");
    expect(html).toContain("2024-11-05");
    expect(html).toContain("agent_whoami");
    expect(html).toContain("read_context");
    expect(html).toContain("build:context");
  });

  it("shows archived hint instead of issuing form for archived agents", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(["agents"], {
      items: [
        {
          id: "lin",
          name: "Lin",
          role: "companion",
          status: "archived",
          tenant_id: 7,
          allowed_scopes: ["pa:agent", "build:context", "build:project"],
          allowed_audiences: [["build", "runtime"].join(".")],
          max_ttl_seconds: 7200,
          tagline: "温柔",
          color: "sky",
          card_sha256: "1111111111111111111111111111111111111111111111111111111111111111",
          active_delegations: 0,
        },
      ],
      total: 1,
    });
    client.setQueryData(["agents", "lin", "delegations", false], { items: [], total: 0 });
    const html = wrap(client);
    expect(html).toContain("已归档");
    expect(html).toContain("已归档的代理不能再签发新委托");
    expect(html).toContain("还没有委托令牌");
    expect(html).not.toContain("签发委托令牌");
  });
});
