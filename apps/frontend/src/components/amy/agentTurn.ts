import type {
  AmyAgentInteraction,
  AmyAgentToolEvent,
  AmyEvent,
  AmyInteractionRespondBody,
  AmyTurnMeta,
} from "../../api/amy";

export function approvalResponseBody(
  outcome: "allowed-once" | "rejected",
): AmyInteractionRespondBody {
  return { outcome };
}

export function optionResponseBody(option: string): AmyInteractionRespondBody {
  return { option };
}

export function answerResponseBody(answer: string): AmyInteractionRespondBody {
  return { answer };
}

export type AgentToolStatus = "running" | "done" | "error";

export interface AgentToolRow {
  call_id: string;
  name: string;
  status: AgentToolStatus;
  summary?: string;
  resultSummary?: string;
}

function optionValue(option: Record<string, unknown>): string | null {
  const value = String(option.value ?? option.label ?? "").trim();
  return value || null;
}

/** 把 agent SSE 事件归并进当前 assistant turn（纯函数，便于刷新/测试复用）。 */
/** 流式助手正文更新：普通 token 追加，message_replace 覆盖为最终文本。 */
export function applyAssistantStreamEvent(content: string, event: AmyEvent): string {
  if (event.type === "token") return content + String(event.content || "");
  if (event.type === "message_replace") return String(event.content || "");
  return content;
}

export function applyAgentEvent(turn: AmyTurnMeta, event: AmyEvent): AmyTurnMeta {
  switch (event.type) {
    case "agent_mode":
      return {
        ...turn,
        agent_mode: typeof event.mode === "string" ? event.mode : turn.agent_mode,
        agent_reason: typeof event.reason === "string" ? event.reason : undefined,
        agent_workspace_id:
          typeof event.workspace_id === "string" ? event.workspace_id : turn.agent_workspace_id,
        agent_workspace_name:
          typeof event.workspace_name === "string" ? event.workspace_name : turn.agent_workspace_name,
        agent_permission:
          typeof event.permission === "string" ? event.permission : turn.agent_permission,
        agent_model_role:
          typeof event.model_role === "string" ? event.model_role : turn.agent_model_role,
        agent_model_degraded:
          typeof event.model_degraded === "boolean"
            ? event.model_degraded
            : turn.agent_model_degraded,
        agent_model_degraded_reason:
          typeof event.model_degraded_reason === "string"
            ? event.model_degraded_reason
            : turn.agent_model_degraded_reason,
      };
    case "agent_run":
      return {
        ...turn,
        agent_session_id:
          typeof event.agent_session_id === "string"
            ? event.agent_session_id
            : turn.agent_session_id,
        agent_run_id:
          typeof event.run_id === "string" ? event.run_id : turn.agent_run_id,
      };
    case "tool_call":
    case "tool_result": {
      const item: AmyAgentToolEvent = {
        type: event.type,
        call_id: typeof event.call_id === "string" ? event.call_id : undefined,
        name: typeof event.name === "string" ? event.name : undefined,
        status: typeof event.status === "string" ? event.status : undefined,
        summary: typeof event.summary === "string" ? event.summary : undefined,
        args_chars: typeof event.args_chars === "number" ? event.args_chars : undefined,
        chars: typeof event.chars === "number" ? event.chars : undefined,
      };
      return {
        ...turn,
        agent_tool_summary: [...(turn.agent_tool_summary ?? []), item],
      };
    }
    case "interaction": {
      const interactionId = String(event.interaction_id || "");
      if (!interactionId) return turn;
      const item: AmyAgentInteraction = {
        interaction_id: interactionId,
        kind: String(event.kind || "approval"),
        human_action: String(event.human_action || ""),
        options: Array.isArray(event.options)
          ? (event.options as AmyAgentInteraction["options"])
          : undefined,
        payload:
          event.payload && typeof event.payload === "object"
            ? (event.payload as Record<string, unknown>)
            : undefined,
        status: "pending",
      };
      const existing = turn.agent_interactions ?? [];
      const next = existing.some((row) => row.interaction_id === interactionId)
        ? existing.map((row) => (row.interaction_id === interactionId ? item : row))
        : [...existing, item];
      return { ...turn, agent_interactions: next };
    }
    case "interaction_closed": {
      const interactionId = String(event.interaction_id || "");
      const status = String(event.status || "answered");
      const next = (turn.agent_interactions ?? []).map((row) =>
        row.interaction_id === interactionId ? { ...row, status } : row,
      );
      return { ...turn, agent_interactions: next };
    }
    case "usage":
      return {
        ...turn,
        agent_usage:
          event.usage && typeof event.usage === "object"
            ? (event.usage as Record<string, unknown>)
            : turn.agent_usage,
      };
    default:
      return turn;
  }
}

export function setInteractionStatus(
  turn: AmyTurnMeta,
  interactionId: string,
  status: string,
): AmyTurnMeta {
  return {
    ...turn,
    agent_interactions: (turn.agent_interactions ?? []).map((row) =>
      row.interaction_id === interactionId ? { ...row, status } : row,
    ),
  };
}

/** 把 call/result 事件对合并成可渲染的工具行。 */
export function agentToolRows(events?: AmyAgentToolEvent[]): AgentToolRow[] {
  const rows: AgentToolRow[] = [];
  for (const event of events ?? []) {
    const callId = String(event.call_id || "");
    const name = String(event.name || "tool");
    if (event.type === "tool_result") {
      let target = callId
        ? [...rows].reverse().find((row) => row.call_id === callId)
        : undefined;
      if (!target) {
        target = [...rows].reverse().find((row) => row.name === name && row.status === "running");
      }
      if (target) {
        target.status = event.status === "error" ? "error" : "done";
        target.resultSummary = event.summary;
      } else {
        rows.push({
          call_id: callId || `${name}-${rows.length}`,
          name,
          status: event.status === "error" ? "error" : "done",
          summary: event.summary,
          resultSummary: event.summary,
        });
      }
      continue;
    }
    rows.push({
      call_id: callId || `${name}-${rows.length}`,
      name,
      status: "running",
      summary: event.summary,
    });
  }
  return rows;
}

export function normalizedOptions(
  interaction: AmyAgentInteraction,
): Array<{ value: string; label: string }> {
  const out: Array<{ value: string; label: string }> = [];
  for (const raw of interaction.options ?? []) {
    if (typeof raw === "string") {
      const value = raw.trim();
      if (value) out.push({ value, label: value });
      continue;
    }
    if (raw && typeof raw === "object") {
      const value = optionValue(raw as Record<string, unknown>);
      const label = String((raw as Record<string, unknown>).label ?? value ?? "").trim();
      if (value) out.push({ value, label: label || value });
    }
  }
  return out;
}
