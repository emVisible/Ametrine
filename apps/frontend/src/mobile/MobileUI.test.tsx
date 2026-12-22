import { afterEach, describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type {
  MobileAttention,
  MobileInbox,
  MobileTaskDetail,
} from "../api/mobile";
import { I18nCtx } from "../i18n/context";
import { translate } from "../i18n";
import { AttentionCard } from "./AttentionCard";
import { PairPage } from "./PairPage";
import { InboxPage } from "./InboxPage";
import { TaskDetailPage } from "./TaskDetailPage";
import { PushToggle } from "./PushToggle";
import { useMobileAuthStore } from "../stores/useMobileAuthStore";
import { MobileDevicesPanel, PairingQr } from "../components/mobile/MobileDevicesPanel";

const i18nValue = {
  lang: "zh-CN" as const,
  setLang: () => {},
  t: (path: Parameters<typeof translate>[1], vars?: Parameters<typeof translate>[2]) =>
    translate("zh-CN", path, vars),
};

function wrap(node: React.ReactNode, options: { client?: QueryClient; route?: string } = {}) {
  const client =
    options.client ??
    new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const content = (
    <QueryClientProvider client={client}>
      <I18nCtx.Provider value={i18nValue}>{node}</I18nCtx.Provider>
    </QueryClientProvider>
  );
  if (!options.route) return renderToStaticMarkup(content);
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[options.route]}>{content}</MemoryRouter>,
  );
}

afterEach(() => {
  useMobileAuthStore.setState({ token: null, device: null });
});

const baseAttention: MobileAttention = {
  id: "a1",
  task_id: "t1",
  kind: "approval",
  human_action: "批准执行 bash：rm -rf /tmp/demo",
  options: [],
  status: "pending",
  created_at: "2026-12-21T10:00:00Z",
  task_title: "修复登录问题",
};

const questionAttention: MobileAttention = {
  ...baseAttention,
  id: "a2",
  kind: "question",
  human_action: "选择发布方案",
  options: [{ value: "canary", label: "灰度发布" }],
};

const taskSummary = {
  id: "t1",
  title: "修复登录问题",
  stage: "needs_you",
  stage_detail: "approval",
  allowed_actions: ["answer", "stop"],
  deliverable_preset: "report",
  latest_report: {
    state: "waiting",
    summary: "等待批准执行清理",
    next_action: "批准后继续",
  },
  pending_attention: baseAttention,
  created_at: "2026-12-21T09:00:00Z",
  updated_at: "2026-12-21T10:00:00Z",
  ended_at: null,
};

const inboxData: MobileInbox = {
  attentions: [baseAttention, questionAttention],
  tasks: [taskSummary],
  generated_at: "2026-12-21T10:00:00Z",
};

const detailData: MobileTaskDetail = {
  ...taskSummary,
  stage: "review_ready",
  allowed_actions: ["continue", "retry", "stop", "steer", "done"],
  latest_report: {
    state: "ready",
    summary: "报告已生成",
    next_action: null,
  },
  pending_attention: null,
  goal: "修复登录失败并给出报告",
  acceptance: ["登录恢复"],
  attentions: [],
  events: [
    { seq: 1, type: "task/created", created_at: "2026-12-21T09:00:00Z" },
    { seq: 2, type: "task/report", created_at: "2026-12-21T10:00:00Z" },
  ],
  evidence: [
    {
      id: "e1",
      kind: "note",
      summary: "本地验证通过",
      hash: "abc",
      created_at: "2026-12-21T10:00:00Z",
    },
  ],
  preflight: {
    ok: false,
    contract: { preset: "report", version: 1 },
    findings: [
      { code: "missing_artifacts", message: "至少需要 1 个非空产物文件，当前 0 个" },
    ],
    checked_at: "2026-12-21T10:00:00Z",
  },
};

describe("mobile components", () => {
  it("renders approval and question attention cards with actions", () => {
    const approvalHtml = renderToStaticMarkup(
      <I18nCtx.Provider value={i18nValue}>
        <AttentionCard attention={baseAttention} onRespond={() => {}} />
      </I18nCtx.Provider>,
    );
    expect(approvalHtml).toContain("审批");
    expect(approvalHtml).toContain("允许一次");
    expect(approvalHtml).toContain("拒绝");
    expect(approvalHtml).toContain("修复登录问题");

    const questionHtml = renderToStaticMarkup(
      <I18nCtx.Provider value={i18nValue}>
        <AttentionCard attention={questionAttention} onRespond={() => {}} />
      </I18nCtx.Provider>,
    );
    expect(questionHtml).toContain("提问");
    expect(questionHtml).toContain("灰度发布");
    expect(questionHtml).toContain("输入回答…");
  });

  it("pair page prefills code from ?code= and shows once-only hint", () => {
    const html = wrap(<PairPage />, { route: "/m/pair?code=ABCDE-FGHJK" });
    expect(html).toContain("配对手机");
    expect(html).toContain('value="ABCDE-FGHJK"');
    expect(html).toContain("完成配对");
    expect(html).toContain("配对码 10 分钟内有效且只能使用一次");
  });

  it("inbox renders pending attentions, tasks and disabled push notice", () => {
    useMobileAuthStore.setState({ token: "amtm_t" });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["mobile", "inbox"], inboxData);
    client.setQueryData(["mobile", "config"], {
      push_enabled: false,
      vapid_public_key: null,
      reason: "not_configured",
    });
    const html = wrap(<InboxPage />, { client, route: "/m" });
    expect(html).toContain("待你处理");
    expect(html).toContain("批准执行 bash");
    expect(html).toContain("允许一次");
    expect(html).toContain("修复登录问题");
    expect(html).toContain("未配置 Web Push");
  });

  it("task detail shows preflight findings with waiver form and allowed controls", () => {
    useMobileAuthStore.setState({ token: "amtm_t" });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["mobile", "task", "t1"], detailData);
    const html = wrap(<TaskDetailPage taskId="t1" />, {
      client,
      route: "/m/tasks/t1",
    });
    expect(html).toContain("修复登录失败并给出报告");
    expect(html).toContain("交付前检查未通过");
    expect(html).toContain("至少需要 1 个非空产物文件");
    expect(html).toContain("忽略检查并完成");
    expect(html).toContain("停止");
    expect(html).toContain("继续");
    expect(html).toContain("重试");
    expect(html).toContain("补充指示");
    expect(html).toContain("本地验证通过");
    expect(html).toContain("task/created");
  });

  it("push toggle renders explicit disabled/unsupported states", () => {
    const client = new QueryClient();
    const disabledHtml = wrap(
      <PushToggle
        config={{ push_enabled: false, vapid_public_key: null, reason: "not_configured" }}
      />,
      { client },
    );
    expect(disabledHtml).toContain("未配置 Web Push");
    const invalidHtml = wrap(
      <PushToggle
        config={{ push_enabled: false, vapid_public_key: null, reason: "invalid_config" }}
      />,
      { client },
    );
    expect(invalidHtml).toContain("Web Push 配置无效");
    const unsupportedHtml = wrap(
      <PushToggle
        config={{ push_enabled: true, vapid_public_key: "AQID", reason: "ok" }}
      />,
      { client },
    );
    expect(unsupportedHtml).toContain("当前浏览器不支持 Web Push");
  });

  it("settings devices panel lists devices, revoke and push readiness", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["mobile", "devices"], {
      devices: [
        {
          id: "d1",
          name: "Pixel 9",
          created_at: "2026-12-21T09:00:00Z",
          last_seen_at: "2026-12-21T09:30:00Z",
          push_subscriptions: 1,
          push_tokens: 2,
        },
      ],
      push: {
        push_enabled: false,
        vapid_public_key: null,
        reason: "not_configured",
        native_push: { provider: "expo", enabled: true },
      },
      pair_url_configured: false,
      pair_base_url: "http://localhost:3000",
    });
    const html = wrap(<MobileDevicesPanel />, { client });
    expect(html).toContain("配对新的移动设备");
    expect(html).toContain("手机访问地址（二维码/链接）");
    expect(html).toContain("http://localhost:3000");
    expect(html).toContain("生成配对码");
    expect(html).toContain("Pixel 9");
    expect(html).toContain("1 个推送订阅");
    expect(html).toContain("2 个 Amy 推送");
    expect(html).toContain("撤销");
    expect(html).toContain("未配置 Web Push");
    expect(html).toContain("Amy 原生推送（Expo）已就绪");
    expect(html).toContain("已配对设备");
  });

  it("renders backend-generated pairing QR only when svg is provided", () => {
    const html = renderToStaticMarkup(
      <PairingQr svg={'<svg viewBox="0 0 10 10"><path d="M0 0h1v1H0z"/></svg>'} />,
    );
    expect(html).toContain('data-testid="mobile-pairing-qr"');
    expect(html).toContain("<svg");
    expect(renderToStaticMarkup(<PairingQr svg={null} />)).toBe("");
  });
});
