// src/api/paos.ts
// PAOS 评测基线（只读 scorecard）API 客户端。
import { apiClient } from "./client";

export type PaosEvalStatus = "pass" | "warn" | "fail";

export interface PaosEvalCheck {
  id:
    | "charter_configured"
    | "ledger_integrity"
    | "memory_trust_gate"
    | "share_contract_policy"
    | "agent_delegation_scope"
    | "understanding_hygiene"
    | "value_feedback_loop"
    | string;
  status: PaosEvalStatus;
  detail: Record<string, unknown>;
}

export interface PaosEvalBaseline {
  format: string;
  generated_at: string;
  tenant_id: number;
  personal_tenant_id: number;
  status: PaosEvalStatus;
  score: { pass: number; warn: number; fail: number; total: number };
  checks: PaosEvalCheck[];
  metrics: {
    ledger: { rows: number; verdict: string; errors: number };
    memory: {
      total: number;
      by_status: Record<string, number>;
      active_trusted: number;
      active_untrusted_tainted: number;
      untrusted_candidates: number;
    };
    charter: { configured: boolean; revision: number; versions: number };
    contracts: {
      owned: Record<string, number>;
      received: Record<string, number>;
      by_resource_type: Record<string, number>;
    };
    agent_delegations: {
      active: number;
      revoked: number;
      expired: number;
      invalid_active: number;
    };
    tasks: {
      total: number;
      done: number;
      terminal: number;
      by_stage: Record<string, number>;
    };
    understanding: {
      total: number;
      active: number;
      fresh: number;
      stale: number;
      candidate: number;
      superseded: number;
      retracted: number;
      active_no_evidence: number;
      workspaces: number;
      stale_rate: number;
    };
    value: {
      evidence: boolean;
      open_quality_signals: number;
      answers: {
        total: number;
        done: number;
        feedback_total: number;
        up: number;
        down: number;
        positive_rate: number | null;
        feedback_coverage: number | null;
      };
      memory: {
        active_total: number;
        active_used: number;
        active_cited: number;
        utilization_rate: number | null;
        citation_rate: number | null;
        feedback_total: number;
        helpful: number;
        stale: number;
        wrong: number;
        corrected: number;
        positive_rate: number | null;
        contested_negative: number;
      };
    };
  };
}

export const paosAPI = {
  evalBaseline: () => apiClient<PaosEvalBaseline>("/paos/eval/baseline"),
};
