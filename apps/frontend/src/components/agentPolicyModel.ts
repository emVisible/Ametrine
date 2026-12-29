import type { AgentMode, AgentPermission, AgentPolicy } from "../api/agent";

export function buildPolicyPatch(input: {
  mode: AgentMode;
  tools: Record<string, boolean>;
  permission: AgentPermission;
  maxPermission: AgentPermission;
  approval: AgentPolicy["approval_policy"];
  fallback: AgentPolicy["fallback_on_unavailable"];
  allowSwitch: boolean;
}): Record<string, unknown> {
  return {
    mode: input.mode,
    tool_groups: Object.fromEntries(
      Object.entries(input.tools).map(([key, enabled]) => [key, { enabled }]),
    ),
    permission: input.permission,
    max_permission: input.maxPermission,
    approval_policy: input.approval,
    fallback_on_unavailable: input.fallback,
    allow_user_mode_switch: input.allowSwitch,
  };
}
