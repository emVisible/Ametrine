import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { PaAttention, PaTask } from "../../api/pa";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { PaHealthBanner } from "./PaHealthBanner";
import { PaWorkbenchView } from "./PaWorkbenchView";
import { ProactiveCandidateCard } from "./ProactiveCandidateCard";
import { TaskCard } from "./TaskCard";
import { AttentionCard } from "./AttentionCard";
import { answerPayload, approvalPayload, optionPayload } from "./attentionPayload";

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
    expect(html).toContain("删除/不可逆风险");
    expect(html).toContain("仅本次有效；拒绝则不执行。");
    expect(html).toContain("原始参数（bash）");
  });

  it("AttentionCard marks read-only and unknown approvals without claiming safety", () => {
    const readHtml = wrap(
      <AttentionCard
        attention={{
          ...approval,
          details: {
            toolName: "read_file",
            details: { name: "read_file", arguments: { path: "README.md" }, summary: "README.md" },
          },
        }}
        onRespond={() => {}}
      />,
    );
    expect(readHtml).toContain("只读");
    const unknownHtml = wrap(
      <AttentionCard
        attention={{
          ...approval,
          details: { toolName: "mystery_tool", details: { name: "mystery_tool", arguments: {} } },
        }}
        onRespond={() => {}}
      />,
    );
    expect(unknownHtml).toContain("范围未知");
    expect(unknownHtml).not.toContain("只读");
  });

  it("AttentionCard response payloads match backend AttentionRespondIn fields", () => {
    expect(approvalPayload("allowed-once")).toEqual({ outcome: "allowed-once" });
    expect(approvalPayload("rejected")).toEqual({ outcome: "rejected" });
    expect(optionPayload("main")).toEqual({ option: "main" });
    expect(answerPayload("feature-x")).toEqual({ answer: "feature-x" });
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
    expect(html).not.toContain("交付契约");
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
    expect(cleanHtml).not.toContain("交付契约");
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
    expect(html).not.toContain("交付契约");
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
