import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { I18nCtx } from "../i18n/context";
import { translate } from "../i18n";
import type { AgentHealth, AgentPolicy, AgentPolicyResponse } from "../api/agent";

const state = vi.hoisted(() => ({
  data: null as AgentPolicyResponse | null,
  health: null as AgentHealth | null,
  isLoading: false,
  isError: false,
  error: null as Error | null,
  mutationError: null as Error | null,
  admin: true,
}));

vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-query")>();
  return {
    ...actual,
    useQuery: (options: { queryKey?: unknown[] }) => ({
      data:
        options.queryKey?.[1] === "health" ? state.health : state.data,
      isLoading: state.isLoading,
      isError: state.isError,
      error: state.error,
    }),
    useMutation: () => ({
      mutate: vi.fn(),
      isPending: false,
      error: state.mutationError,
    }),
    useQueryClient: () => ({ invalidateQueries: vi.fn() }),
  };
});

vi.mock("../hooks/useAuth", () => ({
  useIsAdmin: () => state.admin,
}));

vi.mock("../hooks/useToast", () => ({
  useToast: () => ({ toast: vi.fn() }),
}));

const { AgentPolicyPanel } = await import("./AgentPolicyPanel");
const { buildPolicyPatch } = await import("./agentPolicyModel");

const policy: AgentPolicy = {
  mode: "agent",
  tool_groups: {
    web: { enabled: true },
    filesystem: { enabled: true },
    shell: { enabled: true },
    jobs_schedule: { enabled: true },
    skills_plugins: { enabled: true },
    planning_goals: { enabled: true },
    interaction: { enabled: true },
    documents: { enabled: true },
    ametrine: { enabled: true },
  },
  permission: "workspace-write",
  max_permission: "workspace-write",
  approval_policy: "ask",
  model_role: "build",
  budgets: {
    project_brief_chars: 3000,
    max_injection_chars: 12000,
    max_turns: 12,
    turn_timeout_seconds: 900,
  },
  fallback_on_unavailable: "chat_degraded",
  allow_user_mode_switch: true,
};

const response: AgentPolicyResponse = {
  effective: policy,
  admin_policy: policy,
  mode_source: "admin",
  user_mode: null,
  user_mode_allowed: true,
  runtime: {
    runtime_present: true,
    build_bound: true,
    build_degraded: false,
    reason: "",
  },
};

const health: AgentHealth = {
  generated_at: "2026-12-28T00:00:00Z",
  runtime: {
    dsh_present: true,
    dsh_version: "0.4.0-rc.1",
    build_bound: true,
    build_degraded: false,
    reason: "",
    active_runtimes: 1,
  },
  sessions: { active_hidden: 2 },
  attention: { pending: 3 },
  jobs: { counts: { pending: 4 }, pending: 4, failed: 1, oldest_pending_age_seconds: 10 },
  effects: { counts: { pending: 1 }, pending: 1, failed: 0, oldest_pending_age_seconds: 5 },
  workers_visible: true,
  workers: [
    { name: "bindings", kind: "loop", status: "running", alive: true },
    { name: "pa_effects", kind: "loop", status: "running", alive: true },
    { name: "boom", kind: "loop", status: "failed", alive: false, last_error: "boom" },
  ],
};

function renderPanel() {
  return renderToStaticMarkup(
    <I18nCtx.Provider
      value={{
        lang: "zh-CN",
        setLang: () => {},
        t: (key, vars) => translate("zh-CN", key, vars),
      }}
    >
      <AgentPolicyPanel />
    </I18nCtx.Provider>,
  );
}

beforeEach(() => {
  state.data = response;
  state.health = health;
  state.isLoading = false;
  state.isError = false;
  state.error = null;
  state.mutationError = null;
  state.admin = true;
});

describe("AgentPolicyPanel", () => {
  it("renders admin policy form with all tool groups and readiness status", () => {
    const html = renderPanel();
    expect(html).toContain("Amy 智能体能力");
    expect(html).toContain("联网搜索与抓取");
    expect(html).toContain("Shell 命令");
    expect(html).toContain("Ametrine 上下文/知识库/项目/任务");
    expect(html).toContain("我的对话模式");
    expect(html).toContain("保存策略");
    expect(html).toContain("dsh 与 build 模型已就绪");
    expect(html).toContain('data-testid="agent-admin-form"');
    expect(html).toContain("允许用户自行切换");
    expect(html).toContain("项目任务等待 4 · 失败 1");
    expect(html).toContain("副作用队列等待 1 · 失败 0");
    expect(html).toContain("待处理审批/提问 3");
    expect(html).toContain("活跃 Amy 会话 2");
    expect(html).toContain("Worker 2/3 运行中");
  });

  it("shows read-only state for regular users and hides the admin form", () => {
    state.admin = false;
    state.health = { ...health, workers_visible: false, workers: [] };
    state.data = {
      ...response,
      admin_policy: null,
      user_mode_allowed: false,
      effective: { ...policy, mode: "chat" },
    };
    const html = renderPanel();
    expect(html).not.toContain('data-testid="agent-admin-form"');
    expect(html).toContain("全局策略仅管理员可改");
    expect(html).toContain("管理员未允许切换模式");
    expect(html).toContain("当前生效：chat");
    expect(html).toContain("disabled");
    expect(html).toContain("Worker 运行详情仅管理员可见");
  });

  it("renders runtime warnings and mutation validation errors", () => {
    state.data = {
      ...response,
      runtime: {
        runtime_present: false,
        build_bound: false,
        build_degraded: false,
        reason: "",
      },
    };
    expect(renderPanel()).toContain("dsh 运行时未安装");
    state.data = {
      ...response,
      runtime: {
        runtime_present: true,
        build_bound: false,
        build_degraded: false,
        reason: "",
      },
    };
    expect(renderPanel()).toContain("build 模型未绑定");
    state.data = {
      ...response,
      runtime: {
        runtime_present: true,
        build_bound: true,
        build_degraded: true,
        reason: "OpenCode Go 工具历史兼容性",
      },
    };
    expect(renderPanel()).toContain("OpenCode Go 工具历史兼容性");

    state.data = response;
    state.mutationError = new Error("permission 不能高于 max_permission 上限");
    const errorHtml = renderPanel();
    expect(errorHtml).toContain("保存失败：permission 不能高于 max_permission 上限");
  });

  it("builds the exact admin policy patch payload", () => {
    expect(
      buildPolicyPatch({
        mode: "agent",
        tools: { web: false, shell: true },
        permission: "workspace-write",
        maxPermission: "danger-full-access",
        approval: "never",
        fallback: "error",
        allowSwitch: false,
      }),
    ).toEqual({
      mode: "agent",
      tool_groups: { web: { enabled: false }, shell: { enabled: true } },
      permission: "workspace-write",
      max_permission: "danger-full-access",
      approval_policy: "never",
      fallback_on_unavailable: "error",
      allow_user_mode_switch: false,
    });
  });
});
