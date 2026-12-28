import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import type { PaBriefPreview, PaProjectDetail } from "../../api/pa";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { ProjectStatePanelView } from "./ProjectStatePanel";
import { ProjectWorkbenchView } from "./ProjectWorkbench";
import { TaskSpecCard } from "./TaskSpecCard";
import { TaskCreateForm } from "./TaskCreateDialog";
import { ProjectContextBlock } from "../amy/AmyThread";
import {
  buildProjectEntryPayload,
  buildTaskCreateSpec,
  confirmedTaskSpec,
  projectSyncText,
} from "../../utils/pa";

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
    expect(html).toContain("/dashboard/workbench");
    expect(html).toContain("/amy?project_id=p1");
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

  it("defaults dispatch target to auto and carries explicit targets through specs", () => {
    const autoSpec = buildTaskCreateSpec({
      goal: "继续工作",
      title: "",
      acceptanceText: "",
      projectId: "p1",
      preset: "standard",
      approvalPolicy: "standard",
    });
    expect(autoSpec?.dispatch_mode).toBe("auto");
    expect(autoSpec?.session_id).toBeUndefined();
    const pinned = buildTaskCreateSpec({
      goal: "继续主会话",
      title: "",
      acceptanceText: "",
      projectId: "p1",
      preset: "standard",
      approvalPolicy: "standard",
      dispatchMode: "existing_session",
      sessionId: "s1",
    });
    expect(pinned?.dispatch_mode).toBe("existing_session");
    expect(pinned?.session_id).toBe("s1");
    const confirmed = confirmedTaskSpec(
      { goal: "g", acceptance: [], origin: {}, project_ref: { project_id: "p1" }, context_refs: [], capability_profile: "full", model_binding: "build", budget: {}, approval_policy: "standard" },
      [],
      "p1",
      "standard",
      undefined,
      { mode: "existing_session", sessionId: "s1" },
    );
    expect(confirmed.dispatch_mode).toBe("existing_session");
    expect(confirmed.session_id).toBe("s1");
    const autoConfirmed = confirmedTaskSpec(
      { ...confirmed, session_id: "s1" },
      [],
      "p1",
      "standard",
      undefined,
      { mode: "auto" },
    );
    expect(autoConfirmed.dispatch_mode).toBe("auto");
    expect(autoConfirmed.session_id).toBeUndefined();
  });

  it("shows dispatch target controls and brief hint in task forms", () => {
    const cardHtml = wrap(
      <TaskSpecCard
        spec={{
          title: "继续",
          goal: "继续工作",
          acceptance: [],
          origin: {},
          project_ref: { project_id: "p1" },
          context_refs: [],
          capability_profile: "full",
          model_binding: "build",
          budget: {},
          approval_policy: "standard",
        }}
        projects={[{ id: "p1", name: "Ametrine", root_path: "/repo" }]}
        onConfirm={noop}
        onCancel={noop}
      />,
    );
    expect(cardHtml).toContain("派发目标");
    expect(cardHtml).toContain("自动（优先继续主会话）");
    expect(cardHtml).toContain("项目 brief");
    const formHtml = wrap(
      <TaskCreateForm
        projects={[{ id: "p1", name: "Ametrine" }]}
        onClose={noop}
        onSubmit={noop}
      />,
    );
    expect(formHtml).toContain("派发目标");
    expect(formHtml).toContain("自动（优先继续主会话）");
    expect(formHtml).toContain("项目 brief");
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
    expect(html).toContain("/dashboard/workbench");
  });
});


describe("Project workbench and brief/sync UI", () => {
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

  it("renders project workbench sections and links", () => {
    const html = wrap(
      <ProjectWorkbenchView
        workspaceId="p1"
        detail={fullDetail}
        briefPreview={brief}
        onBack={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onReview={noop}
        onSetPrimary={noop}
        onPromote={noop}
        onToggleBrief={noop}
        onNewTask={noop}
      />,
    );
    expect(html).toContain("返回工作台");
    expect(html).toContain("Ametrine");
    expect(html).toContain("修复登录流程");
    expect(html).toContain("登录改用 cookie 会话");
    expect(html).toContain("不引入 redis 新依赖");
    expect(html).toContain("待同步 1 项");
    expect(html).toContain("持续 repo 会话");
    expect(html).toContain("主会话");
    expect(html).toContain("完成登录修复并跑通测试");
    expect(html).toContain("项目回顾：第二轮");
    expect(html).toContain("新建工作项");
    expect(html).toContain("记住到个人记忆");
    expect(html).toContain("关闭 brief 注入");
    expect(html).toContain("已确认决策：登录改用 cookie 会话");
    expect(html).toContain("/amy?project_id=p1");
    expect(html).toContain("/build/s1");
    expect(html).toContain("← 返回工作台");
  });

  it("shows project workbench loading/error/empty states", () => {
    const loadingHtml = wrap(
      <ProjectWorkbenchView
        workspaceId="p1"
        loading
        onBack={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onReview={noop}
        onSetPrimary={noop}
        onPromote={noop}
        onToggleBrief={noop}
        onNewTask={noop}
      />,
    );
    expect(loadingHtml).toContain("正在读取项目状态");
    const errorHtml = wrap(
      <ProjectWorkbenchView
        workspaceId="p1"
        error="读取失败"
        onBack={noop}
        onAddEntry={noop}
        onConfirm={noop}
        onReject={noop}
        onSync={noop}
        onReview={noop}
        onSetPrimary={noop}
        onPromote={noop}
        onToggleBrief={noop}
        onNewTask={noop}
      />,
    );
    expect(errorHtml).toContain("读取失败");
  });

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
    expect(html).toContain("/dashboard/workbench?project_id=p1");
  });

  it("formats sync text and prefills task creation fields", () => {
    const t = (path: Parameters<typeof translate>[1], vars?: Record<string, string | number>) =>
      translate("zh-CN", path, vars);
    expect(projectSyncText({ pending_jobs: 2, running_jobs: 1 }, t)).toBe("待同步 3");
    expect(projectSyncText({ pending_jobs: 0, running_jobs: 0 }, t)).toBe("已同步");
    const html = wrap(
      <TaskCreateForm
        projects={[
          { id: "p1", name: "Ametrine" },
          { id: "p2", name: "Other" },
        ]}
        initialProjectId="p1"
        initialGoal="补充过期会话测试"
        initialTitle="补充测试"
        onClose={noop}
        onSubmit={noop}
      />,
    );
    expect(html).toContain("补充过期会话测试");
    expect(html).toContain("补充测试");
    expect(html).toContain("Ametrine");
    expect(html).not.toContain("Other");
    expect(html).toContain("自动（优先继续主会话）");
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
