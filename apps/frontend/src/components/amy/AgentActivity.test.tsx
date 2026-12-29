import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import type { AmyTurnMeta } from "../../api/amy";
import {
  AgentInteractionCard,
  AgentModeBadge,
  AgentToolList,
} from "./AgentActivity";
import {
  agentToolRows,
  answerResponseBody,
  applyAgentEvent,
  applyAssistantStreamEvent,
  approvalResponseBody,
  normalizedOptions,
  optionResponseBody,
  setInteractionStatus,
} from "./agentTurn";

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

describe("agent turn reducer", () => {
  it("folds agent_mode/run/tool/interaction/usage SSE events into turn meta", () => {
    let turn: AmyTurnMeta = { route: "answer", status: "streaming" };
    turn = applyAgentEvent(turn, {
      type: "agent_mode",
      mode: "agent",
      workspace_id: "ws-1",
      workspace_name: "Alpha Repo",
      permission: "workspace-write",
      model_role: "build",
      model_degraded: true,
      model_degraded_reason: "OpenCode Go degraded",
    });
    expect(turn.agent_model_degraded).toBe(true);
    expect(turn.agent_model_degraded_reason).toBe("OpenCode Go degraded");
    turn = applyAgentEvent(turn, {
      type: "agent_run",
      agent_session_id: "sess-1",
      run_id: "run-1",
    });
    turn = applyAgentEvent(turn, {
      type: "tool_call",
      call_id: "c1",
      name: "read",
      summary: "read README.md",
      args_chars: 12,
    });
    turn = applyAgentEvent(turn, {
      type: "tool_result",
      call_id: "c1",
      name: "read",
      status: "ok",
      summary: "完成",
      chars: 30,
    });
    turn = applyAgentEvent(turn, {
      type: "interaction",
      interaction_id: "i1",
      kind: "approval",
      human_action: "批准执行 bash：pytest",
      options: [{ value: "allowed-once", label: "允许一次" }, { value: "rejected", label: "拒绝" }],
      payload: { details: { name: "bash", summary: "pytest" } },
    });
    turn = applyAgentEvent(turn, { type: "usage", usage: { input_tokens: 10 } });
    expect(turn.agent_mode).toBe("agent");
    expect(turn.agent_workspace_name).toBe("Alpha Repo");
    expect(turn.agent_session_id).toBe("sess-1");
    expect(turn.agent_run_id).toBe("run-1");
    expect(turn.agent_tool_summary).toHaveLength(2);
    expect(turn.agent_interactions?.[0]).toMatchObject({
      interaction_id: "i1",
      status: "pending",
      kind: "approval",
    });
    expect(turn.agent_usage).toEqual({ input_tokens: 10 });

    const rows = agentToolRows(turn.agent_tool_summary);
    expect(rows).toEqual([
      {
        call_id: "c1",
        name: "read",
        status: "done",
        summary: "read README.md",
        resultSummary: "完成",
      },
    ]);
    const closed = applyAgentEvent(turn, {
      type: "interaction_closed",
      interaction_id: "i1",
      status: "answered",
    });
    expect(closed.agent_interactions?.[0]?.status).toBe("answered");
    expect(
      setInteractionStatus(turn, "i1", "answered").agent_interactions?.[0]?.status,
    ).toBe("answered");
  });

  it("replaces streamed assistant text on message_replace without appending", () => {
    let content = applyAssistantStreamEvent("", { type: "token", content: "先快速验证" });
    content = applyAssistantStreamEvent(content, { type: "token", content: "一下" });
    expect(content).toBe("先快速验证一下");
    content = applyAssistantStreamEvent(content, {
      type: "message_replace",
      content: "现在可以了。",
    });
    expect(content).toBe("现在可以了。");
    expect(applyAssistantStreamEvent(content, { type: "tool_call" })).toBe("现在可以了。");
  });

  it("normalizes interaction options and pairs result events even without call ids", () => {
    expect(
      normalizedOptions({
        interaction_id: "i1",
        kind: "question",
        human_action: "哪个分支？",
        options: ["main", { label: "dev" }],
      }),
    ).toEqual([
      { value: "main", label: "main" },
      { value: "dev", label: "dev" },
    ]);
    const rows = agentToolRows([
      { type: "tool_call", name: "bash", summary: "pytest" },
      { type: "tool_result", name: "bash", status: "error", summary: "failed" },
    ]);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ name: "bash", status: "error", resultSummary: "failed" });
  });
});

describe("agent activity rendering", () => {
  it("renders agent, chat-only and degraded badges with workspace/permission/reason", () => {
    const agentHtml = wrap(
      <AgentModeBadge
        turn={{
          agent_mode: "agent",
          agent_workspace_name: "Alpha Repo",
          agent_permission: "workspace-write",
        }}
      />,
    );
    expect(agentHtml).toContain("智能体");
    expect(agentHtml).toContain("工作区：Alpha Repo");
    expect(agentHtml).toContain("权限：工作区写入");

    const degradedModelHtml = wrap(
      <AgentModeBadge
        turn={{
          agent_mode: "agent",
          agent_workspace_name: "Alpha Repo",
          agent_permission: "workspace-write",
          agent_model_degraded: true,
          agent_model_degraded_reason: "OpenCode Go degraded",
        }}
      />,
    );
    expect(degradedModelHtml).toContain("模型降级");
    expect(degradedModelHtml).toContain("模型降级：OpenCode Go degraded");

    const chatHtml = wrap(<AgentModeBadge turn={{ agent_mode: "chat_only" }} />);
    expect(chatHtml).toContain("仅聊天");

    const degradedHtml = wrap(
      <AgentModeBadge
        turn={{ agent_mode: "degraded", agent_reason: "build 模型未绑定" }}
      />,
    );
    expect(degradedHtml).toContain("工具不可用");
    expect(degradedHtml).toContain("build 模型未绑定");
    expect(wrap(<AgentModeBadge turn={{}} />)).toBe("");
  });

  it("builds interaction response bodies matching backend DTO and restores stored turns", () => {
    expect(approvalResponseBody("allowed-once")).toEqual({ outcome: "allowed-once" });
    expect(approvalResponseBody("rejected")).toEqual({ outcome: "rejected" });
    expect(optionResponseBody("main")).toEqual({ option: "main" });
    expect(answerResponseBody("feature-x")).toEqual({ answer: "feature-x" });

    // 刷新后由消息 meta 恢复：状态徽标/工具摘要/已处理交互仍可见，旧消息无字段时不渲染
    const stored: AmyTurnMeta = {
      agent_mode: "agent",
      agent_workspace_name: "Alpha Repo",
      agent_permission: "workspace-write",
      agent_tool_summary: [
        { type: "tool_call", call_id: "c1", name: "read", summary: "read README.md" },
        { type: "tool_result", call_id: "c1", name: "read", status: "ok", summary: "完成" },
      ],
      agent_interactions: [
        {
          interaction_id: "i1",
          kind: "approval",
          human_action: "批准执行 bash：pytest",
          status: "answered",
        },
      ],
    };
    const html = wrap(
      <div>
        <AgentModeBadge turn={stored} />
        <AgentToolList events={stored.agent_tool_summary} />
        {(stored.agent_interactions ?? []).map((item) => (
          <AgentInteractionCard key={item.interaction_id} interaction={item} onRespond={() => {}} />
        ))}
      </div>,
    );
    expect(html).toContain("智能体");
    expect(html).toContain("Alpha Repo");
    expect(html).toContain("工具调用（1）");
    expect(html).toContain("read");
    expect(html).toContain("已处理");
    expect(html).not.toContain("允许一次");
  });

  it("renders tool progress rows with status and summaries", () => {
    const html = wrap(
      <AgentToolList
        streaming
        events={[
          { type: "tool_call", call_id: "c1", name: "read", summary: "read README.md" },
          { type: "tool_result", call_id: "c1", name: "read", status: "ok", summary: "完成" },
          { type: "tool_call", call_id: "c2", name: "web_search", summary: "query=news" },
          { type: "tool_result", call_id: "c2", name: "web_search", status: "error", summary: "超时" },
        ]}
      />,
    );
    expect(html).toContain("工具调用（2）");
    expect(html).toContain("read");
    expect(html).toContain("完成");
    expect(html).toContain("web_search");
    expect(html).toContain("失败");
    expect(html).toContain("超时");
  });

  it("renders inline approval/question cards and resolved states", () => {
    const approval = wrap(
      <AgentInteractionCard
        interaction={{
          interaction_id: "i1",
          kind: "approval",
          human_action: "批准执行 bash：pytest",
          status: "pending",
        }}
        onRespond={() => {}}
      />,
    );
    expect(approval).toContain("审批");
    expect(approval).toContain("批准执行 bash：pytest");
    expect(approval).toContain("允许一次");
    expect(approval).toContain("拒绝");
    expect(approval).toContain('data-status="pending"');

    const question = wrap(
      <AgentInteractionCard
        interaction={{
          interaction_id: "i2",
          kind: "question",
          human_action: "哪个分支？",
          options: [{ value: "main", label: "main" }, { value: "dev", label: "dev" }],
          status: "pending",
        }}
        onRespond={() => {}}
      />,
    );
    expect(question).toContain("提问");
    expect(question).toContain("哪个分支？");
    expect(question).toContain("main");
    expect(question).toContain("dev");
    expect(question).toContain("输入回答");
    expect(question).toContain("回答");

    const resolved = wrap(
      <AgentInteractionCard
        interaction={{
          interaction_id: "i1",
          kind: "approval",
          human_action: "批准执行 bash：pytest",
          status: "answered",
        }}
        onRespond={() => {}}
      />,
    );
    expect(resolved).toContain("已处理");
    expect(resolved).not.toContain("允许一次");

    const failed = wrap(
      <AgentInteractionCard
        interaction={{
          interaction_id: "i1",
          kind: "approval",
          human_action: "x",
          status: "timed_out",
        }}
        onRespond={() => {}}
      />,
    );
    expect(failed).toContain("已超时");
  });
});
