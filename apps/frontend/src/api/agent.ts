import { apiClient } from "./client";

export type AgentMode = "agent" | "chat";
export type AgentPermission = "read-only" | "workspace-write" | "danger-full-access";

export interface AgentToolGroupPolicy {
  enabled: boolean;
}

export interface AgentBudgets {
  project_brief_chars: number;
  max_injection_chars: number;
  max_turns: number;
  turn_timeout_seconds: number;
}

export interface AgentPolicy {
  mode: AgentMode;
  tool_groups: Record<string, AgentToolGroupPolicy>;
  permission: AgentPermission;
  max_permission: AgentPermission;
  approval_policy: "ask" | "never";
  model_role: "build";
  budgets: AgentBudgets;
  fallback_on_unavailable: "chat_degraded" | "error";
  allow_user_mode_switch: boolean;
}

export interface AgentRuntimeInfo {
  runtime_present: boolean;
  build_bound: boolean;
  build_degraded: boolean;
  reason: string;
}

export interface AgentPolicyResponse {
  effective: AgentPolicy;
  admin_policy: AgentPolicy | null;
  mode_source: "admin" | "user" | string;
  user_mode: AgentMode | null;
  user_mode_allowed: boolean;
  runtime: AgentRuntimeInfo;
}

export interface AgentUserModeResponse {
  user_mode: AgentMode;
  effective_mode: AgentMode;
  mode_source: string;
}

export function getAgentPolicy(): Promise<AgentPolicyResponse> {
  return apiClient<AgentPolicyResponse>("/agent/policy");
}

export function updateAgentPolicy(patch: Record<string, unknown>): Promise<{
  policy: AgentPolicy;
  effective: AgentPolicy;
  invalidated_runtimes: number;
}> {
  return apiClient("/agent/policy", { method: "PUT", body: patch });
}

export function updateAgentMode(mode: AgentMode): Promise<AgentUserModeResponse> {
  return apiClient<AgentUserModeResponse>("/agent/preferences", {
    method: "PUT",
    body: { mode },
  });
}

export interface AgentHealth {
  generated_at: string;
  runtime: {
    dsh_present: boolean;
    dsh_version: string;
    build_bound: boolean;
    build_degraded: boolean;
    reason: string;
    active_runtimes: number;
  };
  sessions: { active_hidden: number };
  attention: { pending: number };
  jobs: {
    counts: Record<string, number>;
    pending: number;
    failed: number;
    oldest_pending_age_seconds: number | null;
  };
  effects: {
    counts: Record<string, number>;
    pending: number;
    failed: number;
    oldest_pending_age_seconds: number | null;
  };
  workers_visible: boolean;
  workers: Array<{
    name: string;
    kind: string;
    status: string;
    alive: boolean;
    last_error?: string | null;
  }>;
}

export function getAgentHealth(): Promise<AgentHealth> {
  return apiClient<AgentHealth>("/agent/health");
}
