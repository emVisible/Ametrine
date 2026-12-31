import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { A2A_REQUESTS_POLL_MS, AgentsPanel } from "./AgentsPanel";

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
    client.setQueryData(["a2a-publications"], {
      items: [
        {
          id: "pub-1",
          public_id: "a2a_0123456789abcdef",
          agent_id: "amy",
          name: "Amy",
          enabled: true,
          allow_requests: true,
          card_url: "/api/a2a/agents/a2a_0123456789abcdef/agent-card",
          card_well_known_url:
            "/.well-known/agent-card/a2a_0123456789abcdef.json",
          rpc_url: "/api/a2a/agents/a2a_0123456789abcdef/rpc",
          public_keys_url: "/api/a2a/keys",
          public_keys_well_known_url: "/.well-known/a2a-keys.json",
          key_id: "a2a-abcdef123456",
          signature_algorithm: "Ed25519",
          card_sha256: "f".repeat(64),
        },
      ],
      total: 1,
      key_id: "a2a-abcdef123456",
    });
    client.setQueryData(["a2a-requests", "a2a_0123456789abcdef"], {
      items: [
        {
          id: "req-1",
          public_id: "a2a_0123456789abcdef",
          agent_id: "amy",
          text: "请整理公开活动议程",
          sender_label: "Remote Agent",
          status: "pending",
          decision_note: "",
          created_at: "2026-12-31T00:00:00+00:00",
        },
      ],
      total: 1,
      counts: { pending: 1, accepted: 0, rejected: 0, dispatched: 0, total: 1 },
    });
    client.setQueryData(["a2a-requests", "a2a_0123456789abcdef", "dispatched"], {
      items: [
        {
          id: "req-2",
          public_id: "a2a_0123456789abcdef",
          agent_id: "amy",
          text: "已转交的外部请求",
          sender_label: "Remote Agent",
          status: "dispatched",
          decision_note: "",
          pa_task_id: "task-123",
          pa_task_stage: "queued",
          created_at: "2026-12-31T00:05:00+00:00",
          dispatched_at: "2026-12-31T00:06:00+00:00",
        },
      ],
      total: 1,
      counts: { pending: 1, accepted: 0, rejected: 0, dispatched: 1, total: 2 },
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
    expect(html).toContain("公网 A2A 名片");
    expect(html).toContain("已发布");
    expect(html).toContain("a2a_0123456789abcdef");
    expect(html).toContain("/api/a2a/agents/a2a_0123456789abcdef/agent-card");
    expect(html).toContain("/api/a2a/agents/a2a_0123456789abcdef/rpc");
    expect(html).toContain("停用公网名片");
    expect(html).toContain("公开请求：开");
    expect(html).toContain("关闭公开请求收件");
    expect(html).toContain("待审公开请求");
    expect(html).toContain("待审 1 · 已接受 0 · 已拒绝 0 · 已转任务 0");
    expect(html).toContain("转为 PA 任务");
    expect(html).toContain("请整理公开活动议程");
    expect(html).toContain("Remote Agent");
    expect(html).toContain("已转任务");
    expect(html).toContain("已转交的外部请求");
    expect(html).toContain("排队中");
    expect(html).toContain("启动任务");
    expect(A2A_REQUESTS_POLL_MS).toBe(15_000);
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
    expect(html).not.toContain("发布公网名片");
  });
});
