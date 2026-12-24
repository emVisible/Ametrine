import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { PaAttention, PaTask, PaTaskSpec } from "../../api/pa";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { TaskCreateForm } from "./TaskCreateDialog";
import { TaskSpecCard } from "./TaskSpecCard";
import { confirmedTaskSpec } from "../../utils/pa";
import { PaHealthBanner } from "./PaHealthBanner";
import { PaWorkbenchView } from "./PaWorkbenchView";
import { ProactiveCandidateCard } from "./ProactiveCandidateCard";
import { TaskCard } from "./TaskCard";
import { AttentionCard } from "./AttentionCard";

function wrap(node: React.ReactNode) {
  return renderToStaticMarkup(
    <I18nCtx.Provider
      value={{
        lang: "zh-CN",
        setLang: () => {},
        t: (path, vars) => translate("zh-CN", path, vars),
      }}
    >
      {node}
    </I18nCtx.Provider>,
  );
}

const spec: PaTaskSpec = {
  title: "修复登录问题",
  goal: "修复登录失败并补测试",
  acceptance: ["测试通过", "报告完成"],
  origin: {},
  project_ref: { project_id: "p1", project_name: "Ametrine" },
  context_refs: [{ type: "kb_document", document_id: "d1", label: "guide.md" }],
  capability_profile: "full",
  model_binding: "build",
  budget: {},
  approval_policy: "standard",
};

const task: PaTask = {
  id: "t1",
  title: "修复登录问题",
  goal: "修复登录失败并补测试",
  acceptance: ["测试通过"],
  origin: {},
  project_ref: { project_id: "p1" },
  context_refs: [],
  capability_profile: "full",
  model_binding: "build",
  budget: {},
  approval_policy: "standard",
  proactive: null,
  stage: "review_ready",
  stage_detail: "",
  allowed_actions: ["continue", "done", "stop"],
  build_session_id: "s1",
  build_session_status: "idle",
  latest_report: {
    id: "r1",
    task_id: "t1",
    run_id: "run1",
    state: "ready",
    summary: "修复完成，测试全过",
    evidence: { tests: ["pytest"] },
    attention_id: null,
    usage: {},
    next_action: null,
    source: "worker",
    created_at: "2026-12-16T00:00:00Z",
  },
  pending_attention: null,
  created_at: "2026-12-16T00:00:00Z",
  updated_at: "2026-12-16T00:00:00Z",
  ended_at: null,
  meta: {},
};

const approval: PaAttention = {
  id: "a1",
  task_id: "t1",
  user_id: 1,
  kind: "approval",
  human_action: "批准执行 bash：rm -rf build",
  details: {
    toolName: "bash",
    details: { name: "bash", arguments: { command: "rm -rf build" }, summary: "rm -rf build" },
  },
  options: [],
  status: "pending",
  reply_to: "interaction-1",
  response: null,
  expires_at: null,
  created_at: "2026-12-16T00:00:00Z",
  answered_at: null,
  task_title: "修复登录问题",
};

describe("PA cards", () => {
  it("TaskSpecCard shows spec details and confirm controls", () => {
    const html = wrap(
      <TaskSpecCard
        spec={spec}
        projects={[
          {
            id: "p1",
            name: "Ametrine",
            root_path: "/tmp/ametrine",
            capabilities: {
              network: { mode: "allowlist", hosts: ["docs.example.com"] },
              extra_read_roots: [],
              git: { enabled: false, provider: "github", scopes: [] },
              write: true,
            },
          },
        ]}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(html).toContain("确认 TaskSpec");
    expect(html).toContain("修复登录问题");
    expect(html).toContain("修复登录失败并补测试");
    expect(html).toContain("测试通过");
    expect(html).toContain("@guide.md");
    expect(html).toContain("Ametrine");
    expect(html).toContain("网络");
    expect(html).toContain("沿用项目");
    expect(html).toContain("项目当前：allowlist：docs.example.com");
    expect(html).toContain("关闭（离线）");
    expect(html).toContain("仅 allowlist 域名");
    expect(html).toContain("完全联网（任意公网）");
    expect(html).toContain("确认并派发");
    expect(html).toContain("取消");
  });

  it("TaskSpecCard exposes deep research as a task template", () => {
    const html = wrap(
      <TaskSpecCard
        spec={{ ...spec, task_profile: "deep_research" }}
        projects={[]}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(html).toContain("任务模板");
    expect(html).toContain("深度研究");
    expect(html).toContain("标准任务");
    expect(html).toContain("多来源检索");
  });

  it("TaskSpecCard shows unknown project network when capabilities are unavailable", () => {
    const html = wrap(
      <TaskSpecCard
        spec={spec}
        projects={[{ id: "p1", name: "Ametrine", root_path: "/tmp/ametrine" }]}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(html).toContain("项目当前：未知");
  });

  it("TaskSpecCard renders explicit full network with the proxy safety hint", () => {
    const html = wrap(
      <TaskSpecCard
        spec={{ ...spec, network: { mode: "full", hosts: [] } }}
        projects={[{ id: "p1", name: "Ametrine", root_path: "/tmp/ametrine" }]}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(html).toContain("完全联网（任意公网）");
    expect(html).toContain("仍经每会话代理");
    expect(html).not.toContain("项目当前：");
  });

  it("TaskCard shows stage, report, session link and allowed controls", () => {
    const html = wrap(<TaskCard task={task} onControl={() => {}} />);
    expect(html).toContain("修复登录问题");
    expect(html).toContain("待审阅");
    expect(html).toContain("修复完成，测试全过");
    expect(html).toContain("/build/s1");
    expect(html).toContain("继续");
    expect(html).toContain("完成");
    expect(html).toContain("停止");
  });

  it("PaHealthBanner shows only non-ready items with actionable fixes", () => {
    const html = wrap(
      <PaHealthBanner
        items={[
          { key: "worker", status: "ready", detail: "ok", fix: "", actionable: "" },
          {
            key: "effect",
            status: "error",
            detail: "1 个 effect 已终止失败",
            fix: "查看 /api/pa/effects",
            actionable: "restart_fix",
          },
        ]}
      />,
    );
    expect(html).toContain("控制面健康");
    expect(html).toContain("effect");
    expect(html).toContain("1 个 effect 已终止失败");
    expect(html).toContain("查看 /api/pa/effects");
    expect(html).not.toContain("worker");
  });

  it("PaHealthBanner renders nothing when all items are ready", () => {
    expect(
      wrap(
        <PaHealthBanner
          items={[{ key: "worker", status: "ready", detail: "ok", fix: "", actionable: "" }]}
        />,
      ),
    ).toBe("");
  });

  it("PaWorkbenchView shows network mode and inherited network state", () => {
    const inherited: PaTask = { ...task, network: null };
    const html = wrap(
      <PaWorkbenchView tasks={[inherited]} selected={inherited} />,
    );
    expect(html).toContain("网络：沿用项目");
    const full: PaTask = { ...task, network: { mode: "full", hosts: [] } };
    const fullHtml = wrap(
      <PaWorkbenchView tasks={[full]} selected={full} />,
    );
    expect(fullHtml).toContain("网络：完全联网（任意公网）");
  });

  it("PaWorkbenchView shows stage board, slots/health, task detail timeline/evidence/attention", () => {
    const selected: PaTask = {
      ...task,
      id: "t-work",
      title: "修复支付回调",
      stage: "needs_you",
      stage_detail: "answer",
      network: { mode: "full", hosts: [] },
      allowed_actions: ["answer", "stop"],
      build_session_id: "s-work",
      prompt_revision: 3,
      latest_report: {
        ...task.latest_report!,
        summary: "等待确认方案",
        usage: { inputTokens: 120, model: "m1" },
      },
      pending_attention: {
        ...approval,
        id: "a-work",
        task_id: "t-work",
      },
      attentions: [],
      evidence: [
        {
          id: "ev1",
          task_id: "t-work",
          run_id: "r1",
          kind: "test",
          ref: "pytest -q",
          hash: "a".repeat(64),
          summary: "pytest 全绿",
          meta: {},
          created_at: "2026-12-16T00:00:00Z",
        },
      ],
    };
    const waiting: PaTask = { ...task, id: "t-wait", title: "排队任务", stage: "queued", latest_report: null };
    const html = wrap(
      <PaWorkbenchView
        tasks={[selected, waiting, { ...task, id: "t-end", title: "已完成任务", stage: "done" }]}
        health={{
          status: "degraded",
          generated_at: "2026-12-16T00:00:00Z",
          items: [
            { key: "worker", status: "ready", detail: "worker 槽位 1/2", fix: "", actionable: "" },
            { key: "effect", status: "error", detail: "1 个 effect 已终止失败", fix: "查看 /api/pa/effects", actionable: "restart_fix" },
            { key: "attention", status: "ready", detail: "1 条待你处理", fix: "", actionable: "" },
          ],
        }}
        selected={selected}
        events={[
          { id: 1, seq: 1, type: "task/created", payload: {}, created_at: "2026-12-16T00:00:00Z" },
          { id: 2, seq: 2, type: "task/report", payload: {}, created_at: "2026-12-16T00:00:00Z" },
        ]}
        onSelect={() => {}}
        onControl={() => {}}
        onRespond={() => {}}
      />,
    );
    expect(html).toContain("需要你");
    expect(html).toContain("执行中");
    expect(html).toContain("待审阅");
    expect(html).toContain("已结束");
    expect(html).toContain("修复支付回调");
    expect(html).toContain("排队任务");
    expect(html).toContain("已完成任务");
    expect(html).toContain("worker 槽位 1/2");
    expect(html).toContain("1 个 effect 已终止失败");
    expect(html).toContain("任务详情 · 修复支付回调");
    expect(html).toContain("需要你 · 等回答");
    expect(html).toContain("网络：完全联网（任意公网）");
    expect(html).not.toContain("· answer");
    expect(html).toContain("提示词版本：3");
    expect(html).toContain("pytest 全绿");
    expect(html).toContain("task/created");
    expect(html).toContain("批准执行 bash：rm -rf build");
    expect(html).toContain("允许一次");
    expect(html).toContain("拒绝");
  });

  it("PaWorkbenchView shows the memories behind a task from snapshot or fallback refs", () => {
    const withSnapshot = {
      ...task,
      meta: {
        memory_snapshot: [
          {
            event_id: "ev-000007",
            excerpt: "回答先给结论",
            date: "2026-12-22",
          },
        ],
      },
    };
    const html = wrap(
      <PaWorkbenchView tasks={[withSnapshot]} selected={withSnapshot} events={[]} />,
    );
    expect(html).toContain("依据的记忆");
    expect(html).toContain("ev-000007");
    expect(html).toContain("2026-12-22");
    expect(html).toContain("回答先给结论");

    const fallback = {
      ...task,
      meta: {},
      context_refs: [
        {
          type: "personal_quote",
          event_id: "ev-000009",
          label: "先列事实",
        },
      ],
    };
    const fallbackHtml = wrap(
      <PaWorkbenchView tasks={[fallback]} selected={fallback} events={[]} />,
    );
    expect(fallbackHtml).toContain("依据的记忆");
    expect(fallbackHtml).toContain("ev-000009");
    expect(fallbackHtml).toContain("先列事实");

    const without = wrap(
      <PaWorkbenchView tasks={[task]} selected={task} events={[]} />,
    );
    expect(without).not.toContain("依据的记忆");
  });

  it("PaWorkbenchView shows explicit context refs and truncation honestly", () => {
    const withContext = {
      ...task,
      context_refs: [
        {
          type: "kb_document",
          document_id: "d1",
          title: "guide.md",
          label: "guide.md",
          truncated: true,
        },
        {
          type: "local_file",
          root_id: "r1",
          path: "notes/plan.md",
          label: "本地文件 notes/plan.md",
        },
      ],
      context_truncated: true,
    };
    const html = wrap(
      <PaWorkbenchView tasks={[withContext]} selected={withContext} events={[]} />,
    );
    expect(html).toContain("显式上下文引用");
    expect(html).toContain("guide.md");
    expect(html).toContain("已截断");
    expect(html).toContain("本地文件 notes/plan.md");
    expect(html).toContain("部分引用内容超出上下文预算");
    expect(html).toContain('data-testid="pa-context-truncated"');

    const withoutTruncation = wrap(
      <PaWorkbenchView
        tasks={[{ ...task, context_refs: [withContext.context_refs[1]!] }]}
        selected={{ ...task, context_refs: [withContext.context_refs[1]!] }}
        events={[]}
      />,
    );
    expect(withoutTruncation).toContain("显式上下文引用");
    expect(withoutTruncation).not.toContain("部分引用内容超出上下文预算");
  });

  it("PaWorkbenchView routes blocked completion through explicit preflight waiver", () => {
    const contract = {
      preset: "report",
      version: 1,
      min_artifacts: 1,
      required_evidence: [],
      scan_placeholders: true,
    };
    const blocked: PaTask = {
      ...task,
      deliverable_contract: contract,
      deliverable_preset: "report",
      preflight: {
        ok: false,
        contract,
        checked_at: "2026-12-22T00:00:00Z",
        findings: [
          {
            code: "artifact_empty",
            path: "out.md",
            message: "out.md: 产物是空文件（0 字节）",
          },
        ],
      },
    };
    const html = wrap(
      <PaWorkbenchView
        tasks={[blocked]}
        selected={blocked}
        onControl={() => {}}
      />,
    );
    expect(html).toContain("交付前检查未通过");
    expect(html).toContain("out.md: 产物是空文件");
    expect(html).toContain("忽略检查并完成");
    expect(html).toContain(">继续</button>");
    expect(html).not.toContain(">完成</button>");
  });

  it("ProactiveCandidateCard shows source/why/suggested spec and dispatch/ignore/observe", () => {
    const html = wrap(
      <ProactiveCandidateCard
        trigger={{
          id: "tr1",
          source_id: "src1",
          kind: "file",
          title: "note.md",
          text: "Fix auth regression",
          actor: "file-source",
          refs: [],
          meta: {
            source_title: "Inbox",
            why: "观察模式：命中规则 认证修复，本来会派发此任务",
            would_create_task: true,
            proposed_spec: {
              title: "修复认证问题",
              goal: "来自来源的任务：Fix auth regression",
            },
          },
          cursor: "/tmp/note.md",
          status: "would_create",
          policy_version: 1,
          task_id: null,
          created_at: "2026-12-16T00:00:00Z",
          updated_at: "2026-12-16T00:00:00Z",
          processed_at: null,
        }}
        onAction={() => {}}
      />,
    );
    expect(html).toContain("would_create");
    expect(html).toContain("Fix auth regression");
    expect(html).toContain("Inbox");
    expect(html).toContain("本来会派发此任务");
    expect(html).toContain("修复认证问题");
    expect(html).toContain("派发");
    expect(html).toContain("忽略");
    expect(html).toContain("保持观察");
  });

  it("AttentionCard renders approval details and allow/reject actions", () => {
    const html = wrap(<AttentionCard attention={approval} onRespond={() => {}} />);
    expect(html).toContain("审批");
    expect(html).toContain("批准执行 bash：rm -rf build");
    expect(html).toContain("允许一次");
    expect(html).toContain("拒绝");
    expect(html).toContain("修复登录问题");
  });

  it("AttentionCard renders question options and custom answer input", () => {
    const html = wrap(
      <AttentionCard
        attention={{
          ...approval,
          kind: "question",
          human_action: "用哪个分支？",
          details: { questions: [{ id: "q1", question: "用哪个分支？" }] },
          options: [{ label: "main" }, { label: "dev" }],
        }}
        onRespond={() => {}}
      />,
    );
    expect(html).toContain("提问");
    expect(html).toContain("用哪个分支？");
    expect(html).toContain("main");
    expect(html).toContain("dev");
    expect(html).toContain("回答");
  });

  it("TaskCard uses readable stage details and report state labels", () => {
    const html = wrap(
      <TaskCard
        task={{
          ...task,
          stage: "review_ready",
          stage_detail: "review",
          latest_report: { ...task.latest_report!, state: "ready" },
        }}
        onControl={() => {}}
      />,
    );
    expect(html).toContain("待审阅");
    expect(html).not.toContain("待审阅 · 待审阅");
    expect(html).toContain("有结果");
    expect(html).not.toContain(">ready<");
  });

  it("TaskSpecCard exposes versioned delivery presets and keeps the default standard", () => {
    const html = wrap(
      <TaskSpecCard
        spec={spec}
        projects={[{ id: "p1", name: "Ametrine", root_path: "/tmp/ametrine" }]}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(html).toContain("交付契约");
    expect(html).toContain('value="standard"');
    expect(html).toContain("标准");
    expect(html).toContain("代码改动");
    expect(html).toContain("文档 / 报告");
    expect(html).toContain("提交就绪报告即可");

    const reportHtml = wrap(
      <TaskSpecCard
        spec={{ ...spec, deliverable_preset: "report" }}
        projects={[{ id: "p1", name: "Ametrine", root_path: "/tmp/ametrine" }]}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(reportHtml).toContain("至少交付 1 个非空产物文件");
    expect(reportHtml).toMatch(/<option value="report" selected="">/);
  });

  it("TaskSpecCard shows local read-only refs, the picker entry and carries refs on confirm", () => {
    const localRef = {
      type: "local_file",
      root_id: "r1",
      path: "notes/plan.md",
      label: "本地文件 notes/notes/plan.md",
    };
    const html = wrap(
      <TaskSpecCard
        spec={{ ...spec, context_refs: [...spec.context_refs, localRef] }}
        projects={[{ id: "p1", name: "Ametrine", root_path: "/tmp/ametrine" }]}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(html).toContain("@本地文件 notes/notes/plan.md");
    expect(html).toContain("添加上下文引用");
    expect(html).toContain("移除引用");

    const confirmed = confirmedTaskSpec(
      { ...spec, context_refs: [] },
      [localRef],
      "p1",
      "report",
      undefined,
    );
    expect(confirmed.context_refs).toEqual([localRef]);
    expect(confirmed.deliverable_preset).toBe("report");
    expect(confirmed.project_ref.project_id).toBe("p1");
    expect("network" in confirmed).toBe(false);
  });

  it("TaskSpecCard shows memories to carry in and keeps removals out of the confirmed spec", () => {
    const memoryRef = {
      type: "personal_quote",
      event_id: "ev-000007",
      label: "回答先给结论再解释",
    };
    const html = wrap(
      <TaskSpecCard
        spec={{ ...spec, context_refs: [memoryRef, ...spec.context_refs] }}
        projects={[{ id: "p1", name: "Ametrine", root_path: "/tmp/ametrine" }]}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(html).toContain("将带入的记忆");
    expect(html).toContain("回答先给结论再解释");
    expect(html).toContain("ev-000007");
    expect(html).toContain("只带入这里保留的个人记忆");
    expect(html).not.toContain("@回答先给结论再解释");
    expect(html).toContain("@guide.md");

    const kept = confirmedTaskSpec(
      { ...spec, context_refs: [memoryRef] },
      [memoryRef],
      "p1",
      "standard",
      undefined,
    );
    expect(kept.context_refs).toEqual([memoryRef]);
    const removed = confirmedTaskSpec(
      { ...spec, context_refs: [memoryRef] },
      [],
      "p1",
      "standard",
      undefined,
    );
    expect(removed.context_refs).toEqual([]);
  });

  it("TaskCreateForm previews recalled memories as checked items and states empty/loading/error honestly", () => {
    const baseProps = {
      projects: [{ id: "p1", name: "Ametrine" }],
      initialGoal: "按我的偏好整理报告",
      onClose: () => {},
      onSubmit: () => {},
    };
    const withMemory = wrap(
      <TaskCreateForm
        {...baseProps}
        memoryItems={[
          { event_id: "ev-000007", excerpt: "回答先给结论再解释" },
          { event_id: "ev-000008", excerpt: "不要用 pnpm" },
        ]}
      />,
    );
    expect(withMemory).toContain("将带入的记忆");
    expect(withMemory).toContain("回答先给结论再解释");
    expect(withMemory).toContain("ev-000007");
    expect(withMemory).toContain("不要用 pnpm");
    expect(withMemory).toContain("来自个人记忆");
    expect(withMemory).toMatch(/type="checkbox"[^>]*checked/);

    const empty = wrap(<TaskCreateForm {...baseProps} memoryItems={[]} />);
    expect(empty).toContain("没有找到相关记忆");
    expect(empty).not.toContain("来自个人记忆");

    const loading = wrap(
      <TaskCreateForm {...baseProps} memoryItems={[]} memoryLoading />,
    );
    expect(loading).toContain("正在查找相关记忆…");

    const failed = wrap(
      <TaskCreateForm
        {...baseProps}
        memoryItems={[]}
        memoryError="boom"
      />,
    );
    expect(failed).toContain("记忆召回失败（不影响派发）：boom");
    expect(failed).toContain("派发任务");
  });

  it("TaskCard shows delivery contract and preflight findings with explicit waive control", () => {
    const contract = {
      preset: "report",
      version: 1,
      min_artifacts: 1,
      required_evidence: [],
      scan_placeholders: true,
    };
    const blocked: PaTask = {
      ...task,
      deliverable_contract: contract,
      deliverable_preset: "report",
      preflight: {
        ok: false,
        contract,
        checked_at: "2026-12-21T00:00:00Z",
        findings: [
          {
            code: "missing_artifacts",
            message: "至少需要 1 个非空产物文件，当前 0 个",
          },
          {
            code: "placeholder_todo",
            path: "out.md",
            line: 3,
            token: "TODO",
            message: "out.md:3 残留占位内容「TODO」",
          },
        ],
      },
    };
    const html = wrap(<TaskCard task={blocked} onControl={() => {}} />);
    expect(html).toContain("交付契约：文档 / 报告 v1");
    expect(html).toContain("交付前检查未通过");
    expect(html).toContain("至少需要 1 个非空产物文件");
    expect(html).toContain("out.md:3 残留占位内容");
    expect(html).toContain("忽略检查并完成");
    expect(html).not.toContain(">完成</button>");

    const clean: PaTask = {
      ...blocked,
      preflight: { ...blocked.preflight!, ok: true, findings: [] },
    };
    const cleanHtml = wrap(<TaskCard task={clean} onControl={() => {}} />);
    expect(cleanHtml).toContain("交付契约：文档 / 报告 v1");
    expect(cleanHtml).not.toContain("交付前检查未通过");
    expect(cleanHtml).not.toContain("忽略检查并完成");
    expect(cleanHtml).toContain(">完成</button>");
  });

  it("TaskCard hides waive action when done is not an allowed action", () => {
    const contract = {
      preset: "code_change",
      version: 1,
      min_artifacts: 0,
      required_evidence: ["test"],
      scan_placeholders: false,
    };
    const html = wrap(
      <TaskCard
        task={{
          ...task,
          stage: "working",
          allowed_actions: ["steer", "stop"],
          deliverable_contract: contract,
          deliverable_preset: "code_change",
          preflight: {
            ok: false,
            contract,
            checked_at: "2026-12-21T00:00:00Z",
            findings: [{ code: "missing_evidence", message: "缺少 test 证据" }],
          },
        }}
        onControl={() => {}}
      />,
    );
    expect(html).toContain("交付契约：代码改动 v1");
    expect(html).toContain("缺少 test 证据");
    expect(html).not.toContain("忽略检查并完成");
  });

  it("keeps unknown report states and stage details visible instead of mamybeling them", () => {
    const html = wrap(
      <TaskCard
        task={{
          ...task,
          stage: "working",
          stage_detail: "new-machine-detail",
          latest_report: { ...task.latest_report!, state: "paused_by_policy" },
        }}
        onControl={() => {}}
      />,
    );
    expect(html).toContain("paused_by_policy");
    expect(html).toContain("new-machine-detail");
    expect(html).not.toContain("进行中");
  });

});
