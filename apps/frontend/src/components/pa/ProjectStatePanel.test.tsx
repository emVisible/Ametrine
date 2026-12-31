import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import type { PaBriefPreview, PaProjectDetail } from "../../api/pa";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { ProjectStatePanelView } from "./ProjectStatePanel";
import { ProjectContextBlock } from "../amy/AmyThread";
import { buildProjectEntryPayload, projectSyncText } from "../../utils/pa";

function wrap(node: React.ReactNode) {
  return renderToStaticMarkup(
    <I18nCtx.Provider
      value={{
        lang: "zh-CN",
        setLang: () => {},
        t: (path, vars) => translate("zh-CN", path, vars),
      }}
    >
      <MemoryRouter>{node}</MemoryRouter>
    </I18nCtx.Provider>,
  );
}

const detail: PaProjectDetail = {
  project: {
    id: "p1",
    name: "Ametrine",
    slug: "ametrine",
    root_path: "/repo/ametrine",
    primary_session_id: "s1",
  },
  state: {
    workspace_id: "p1",
    revision: 3,
    updated_at: "2026-12-28T01:00:00Z",
    state: {
      focus: "修复登录流程",
      brief: "主会话持续工作中",
      decisions: [
        {
          log_id: 11,
          text: "登录改用 cookie 会话",
          source: {},
          actor: "user",
          created_at: "2026-12-28T00:00:00Z",
        },
      ],
      constraints: [],
      open_loops: [
        {
          log_id: 12,
          text: "补充过期会话测试",
          source: {},
          actor: "user",
          created_at: "2026-12-28T00:00:00Z",
        },
      ],
      next_steps: [],
      notes: [],
      recent_changes: [],
      last_review: {
        log_id: 40,
        summary: "项目回顾：已确认决策 1 条，未决问题 1 条。",
        created_at: "2026-12-28T00:50:00Z",
      },
    },
  },
  candidates: [
    {
      id: 21,
      workspace_id: "p1",
      session_id: "s1",
      kind: "constraint",
      status: "candidate",
      summary: "不引入 redis 新依赖",
      payload: { text: "不引入 redis 新依赖" },
      source: {},
      actor: "agent",
      created_at: "2026-12-28T00:30:00Z",
    },
  ],
  sessions: [
    {
      id: "s1",
      title: "持续 repo 会话",
      kind: "build",
      status: "idle",
      updated_at: "2026-12-28T00:40:00Z",
      latest_checkpoint: {
        log_id: 31,
        session_id: "s1",
        summary: "完成登录修复并跑通测试",
        changed_files: ["login.py"],
        created_at: "2026-12-28T00:35:00Z",
      },
    },
    {
      id: "s2",
      title: "旁支会话",
      kind: "build",
      status: "idle",
      updated_at: "2026-12-28T00:20:00Z",
      latest_checkpoint: null,
    },
  ],
  checkpoints: [
    {
      id: 31,
      workspace_id: "p1",
      session_id: "s1",
      kind: "checkpoint",
      status: "applied",
      summary: "完成登录修复并跑通测试",
      payload: {},
      source: {},
      actor: "system",
      created_at: "2026-12-28T00:35:00Z",
    },
  ],
  tasks: [
    {
      id: "t1",
      title: "修复登录",
      goal: "g",
      acceptance: [],
      origin: {},
      project_ref: {},
      context_refs: [],
      capability_profile: "full",
      model_binding: "build",
      budget: {},
      approval_policy: "standard",
      proactive: null,
      stage: "working",
      stage_detail: "",
      allowed_actions: [],
      build_session_id: "s1",
      build_session_status: "idle",
      latest_report: null,
      pending_attention: null,
      created_at: "2026-12-28T00:00:00Z",
      updated_at: "2026-12-28T00:00:00Z",
      ended_at: null,
      meta: {},
    },
  ],
};

const noop = () => {};

describe("ProjectStatePanel", () => {
  it("renders confirmed state, candidates, sessions, checkpoints and links", () => {
    const html = wrap(
      <ProjectStatePanelView
        workspaceId="p1"
        detail={detail}
        onClose={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onSetPrimary={noop}
        onRebuild={noop}
        onPromote={noop}
        onReview={noop}
      />,
    );
    expect(html).toContain("Ametrine");
    expect(html).toContain("状态版本 v3");
    expect(html).toContain("修复登录流程");
    expect(html).toContain("登录改用 cookie 会话");
    expect(html).toContain("补充过期会话测试");
    expect(html).toContain("不引入 redis 新依赖");
    expect(html).toContain("确认");
    expect(html).toContain("拒绝");
    expect(html).toContain("同步到 PA");
    expect(html).toContain("主会话");
    expect(html).toContain("设为主会话");
    expect(html).toContain("完成登录修复并跑通测试");
    expect(html).toContain("修复登录");
    expect(html).toContain("记住到个人记忆");
    expect(html).toContain("生成项目回顾");
    expect(html).toContain("项目回顾：已确认决策 1 条");
    expect(html).toContain("/amy?workspace=p1");
    expect(html).not.toContain("project_id=");
    expect(html).toContain("/build/s1");
    expect(html).not.toContain("选中的候选");
  });

  it("shows empty, loading and error states without crashing", () => {
    const emptyHtml = wrap(
      <ProjectStatePanelView
        workspaceId="p1"
        detail={{
          project: { id: "p1", name: "空项目", slug: "empty", root_path: "/tmp/empty" },
          state: {
            workspace_id: "p1",
            revision: 0,
            updated_at: null,
            state: {
              focus: "",
              brief: "",
              decisions: [],
              constraints: [],
              open_loops: [],
              next_steps: [],
              notes: [],
              recent_changes: [],
            },
          },
          candidates: [],
          sessions: [],
          checkpoints: [],
          tasks: [],
        }}
        onClose={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onSetPrimary={noop}
      />,
    );
    expect(emptyHtml).toContain("还没有项目状态条目");
    expect(emptyHtml).toContain("没有待确认候选");
    expect(emptyHtml).toContain("还没有项目会话");
    const loadingHtml = wrap(
      <ProjectStatePanelView
        workspaceId="p1"
        loading
        onClose={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onSetPrimary={noop}
      />,
    );
    expect(loadingHtml).toContain("正在读取项目状态");
    const errorHtml = wrap(
      <ProjectStatePanelView
        workspaceId="p1"
        error="请求失败"
        onClose={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onSetPrimary={noop}
      />,
    );
    expect(errorHtml).toContain("请求失败");
  });

  it("builds trimmed project entry payloads and rejects blank text", () => {
    expect(buildProjectEntryPayload("note", "  补充 README 示例  ")).toEqual({
      kind: "note",
      text: "补充 README 示例",
    });
    expect(buildProjectEntryPayload("decision", "   ")).toBeNull();
    expect(buildProjectEntryPayload("constraint", "x".repeat(5000))?.text).toHaveLength(4000);
  });

  it("renders Amy project context citations with project and session links", () => {
    const html = wrap(
      <ProjectContextBlock
        context={{
          projects: [
            {
              id: "p1",
              name: "Ametrine",
              revision: 3,
              checkpoint_ids: [31],
              session_ids: ["s1"],
            },
          ],
        }}
      />,
    );
    expect(html).toContain("项目上下文");
    expect(html).toContain("Ametrine");
    expect(html).toContain("项目状态 v3");
    expect(html).toContain("检查点 31");
    expect(html).toContain("/build/s1");
    expect(html).not.toContain("/dashboard/workbench");
  });
});


describe("Project state panel brief/sync UI", () => {
  const fullDetail: PaProjectDetail = {
    ...detail,
    sync: {
      pending_jobs: 1,
      running_jobs: 0,
      latest_checkpoint_id: 31,
      last_checkpoint_at: "2026-12-28T00:35:00Z",
      last_synced_at: "2026-12-28T00:35:00Z",
    },
    reviews: [
      {
        id: 40,
        workspace_id: "p1",
        session_id: "s1",
        kind: "project_review",
        status: "applied",
        summary: "项目回顾：已确认决策 1 条",
        payload: {},
        source: {},
        actor: "user",
        created_at: "2026-12-28T00:50:00Z",
      },
      {
        id: 41,
        workspace_id: "p1",
        session_id: "s1",
        kind: "project_review",
        status: "applied",
        summary: "项目回顾：第二轮",
        payload: {},
        source: {},
        actor: "user",
        created_at: "2026-12-28T01:00:00Z",
      },
    ],
    primary_session: {
      id: "s1",
      title: "持续 repo 会话",
      kind: "build",
      status: "idle",
      updated_at: "2026-12-28T00:40:00Z",
    },
  };
  const brief: PaBriefPreview = {
    workspace_id: "p1",
    enabled: true,
    revision: 3,
    text: "<project_state version=\"3\">已确认决策：登录改用 cookie 会话</project_state>",
    chars: 60,
    limit: 3000,
  };

  it("panel shows sync, brief preview, reviews, primary session and new work item action", () => {
    const html = wrap(
      <ProjectStatePanelView
        workspaceId="p1"
        detail={fullDetail}
        briefPreview={brief}
        onClose={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onSetPrimary={noop}
        onPromote={noop}
        onReview={noop}
        onToggleBrief={noop}
        onNewTask={noop}
      />,
    );
    expect(html).toContain("待同步 1 项");
    expect(html).toContain("项目 brief");
    expect(html).toContain("已确认决策：登录改用 cookie 会话");
    expect(html).toContain("最近项目回顾");
    expect(html).toContain("项目回顾：第二轮");
    expect(html).toContain("主会话");
    expect(html).toContain("新建工作项");
    expect(html).toContain("/amy?workspace=p1");
  });

  it("formats project sync text", () => {
    const t = (path: Parameters<typeof translate>[1], vars?: Record<string, string | number>) =>
      translate("zh-CN", path, vars);
    expect(projectSyncText({ pending_jobs: 2, running_jobs: 1 }, t)).toBe("待同步 3");
    expect(projectSyncText({ pending_jobs: 0, running_jobs: 0 }, t)).toBe("已同步");
  });
});


describe("Project understanding section", () => {
  it("renders active/candidate claims, stale badge and distill action", () => {
    const html = wrap(
      <ProjectStatePanelView
        workspaceId="p1"
        detail={detail}
        understandings={[
          {
            id: "c1",
            workspace_id: "p1",
            kind: "architecture",
            text: "核心版本常量位于 src/core.py",
            scope: { type: "path", value: "src/core.py" },
            evidence: [{ type: "file", path: "src/core.py" }],
            depends_on: [{ path: "src/core.py", sha256: "abc" }],
            status: "active",
            verification: "evidenced",
            stale: false,
            origin: "manual",
            created_at: "2026-12-30T00:00:00Z",
            updated_at: "2026-12-30T00:00:00Z",
          },
          {
            id: "c2",
            workspace_id: "p1",
            kind: "gotcha",
            text: "旧理解：已被变更的文件引用",
            scope: { type: "repo", value: "repo" },
            evidence: [{ type: "file", path: "src/core.py" }],
            depends_on: [{ path: "src/core.py", sha256: "abc" }],
            status: "active",
            verification: "inferred",
            stale: true,
            stale_reason: "file_changed:src/core.py",
            origin: "llm",
            created_at: "2026-12-30T00:00:00Z",
            updated_at: "2026-12-30T00:00:00Z",
          },
        ]}
        onClose={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onSetPrimary={noop}
        onAddUnderstanding={noop}
        onConfirmUnderstanding={noop}
        onVerifyUnderstanding={noop}
        onDistillUnderstanding={noop}
        onDraftFromUnderstanding={() => {}}
      />,
    );
    expect(html).toContain("项目理解");
    expect(html).toContain("核心版本常量位于 src/core.py");
    expect(html).toContain("旧理解：已被变更的文件引用");
    expect(html).toContain("已过期");
    expect(html).toContain("蒸馏候选");
    expect(html).toContain("基于理解起草");
    expect(html).toContain("file_changed:src/core.py");
  });

  it("hides draft action when no active fresh claim exists", () => {
    const html = wrap(
      <ProjectStatePanelView
        workspaceId="p1"
        detail={detail}
        understandings={[
          {
            id: "c2",
            workspace_id: "p1",
            kind: "gotcha",
            text: "旧理解",
            scope: { type: "repo", value: "repo" },
            evidence: [],
            depends_on: [],
            status: "active",
            verification: "inferred",
            stale: true,
            origin: "llm",
            created_at: "2026-12-30T00:00:00Z",
            updated_at: "2026-12-30T00:00:00Z",
          },
        ]}
        onClose={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onSetPrimary={noop}
        onDraftFromUnderstanding={() => {}}
      />,
    );
    expect(html).not.toContain("基于理解起草");
  });
});

describe("Amy project quick actions", () => {
  it("renders message and new work item actions in project context", () => {
    const html = wrap(
      <ProjectContextBlock
        context={{
          projects: [
            {
              id: "p1",
              name: "Ametrine",
              revision: 3,
              checkpoint_ids: [31],
              session_ids: ["s1"],
            },
          ],
        }}
        onSendMessage={() => {}}
        onNewTask={() => {}}
      />,
    );
    expect(html).toContain("给主会话发消息");
    expect(html).toContain("新建工作项");
    expect(html).toContain("Ametrine");
    expect(html).toContain("项目上下文");
  });
});
