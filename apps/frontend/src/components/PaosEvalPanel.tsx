// src/components/PaosEvalPanel.tsx
// PAOS 评测基线：只读确定性 scorecard（实例/记忆/合同/委托/任务）。
import { useQuery } from "@tanstack/react-query";
import { paosAPI } from "../api/paos";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import { Panel, StatusBadge } from "./ui";

const CHECK_KEY: Record<string, MsgKey> = {
  charter_configured: "paos.evalCheckCharter",
  ledger_integrity: "paos.evalCheckLedger",
  memory_trust_gate: "paos.evalCheckMemory",
  share_contract_policy: "paos.evalCheckContracts",
  agent_delegation_scope: "paos.evalCheckDelegations",
  understanding_hygiene: "paos.evalCheckUnderstanding",
  value_feedback_loop: "paos.evalCheckValue",
};

function statusTone(status: string) {
  if (status === "pass") return "success" as const;
  if (status === "warn") return "warning" as const;
  return "danger" as const;
}

function statusLabel(status: string, t: (key: MsgKey) => string) {
  if (status === "pass") return t("paos.evalStatusPass");
  if (status === "warn") return t("paos.evalStatusWarn");
  return t("paos.evalStatusFail");
}

export function PaosEvalPanel() {
  const { t } = useI18n();
  const baselineQ = useQuery({
    queryKey: ["paos", "eval", "baseline"],
    queryFn: paosAPI.evalBaseline,
    staleTime: 30_000,
  });
  const data = baselineQ.data;

  return (
    <Panel
      title={t("paos.evalTitle")}
      description={t("paos.evalDesc")}
      bodyClass="space-y-2 px-4 py-3"
    >
      {baselineQ.isLoading && !data && (
        <p className="text-[11px] text-ink-subtle">{t("paos.evalLoading")}</p>
      )}
      {baselineQ.error && !data && (
        <p className="text-[11px] text-danger">
          {t("paos.evalLoadFailed", {
            msg: (baselineQ.error as Error).message,
          })}
        </p>
      )}
      {data && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge tone={statusTone(data.status)}>
              {statusLabel(data.status, t)}
            </StatusBadge>
            <span className="text-[11px] text-ink-muted">
              {t("paos.evalScore", data.score)}
            </span>
            <button
              type="button"
              className="a-btn a-btn-outline ml-auto !py-1 text-[11px]"
              disabled={baselineQ.isFetching}
              onClick={() => baselineQ.refetch()}
            >
              {t("paos.evalRefresh")}
            </button>
          </div>
          <ul className="space-y-1">
            {data.checks.map((check) => (
              <li
                key={check.id}
                className="flex flex-wrap items-center gap-1.5 text-[11px] text-ink-muted"
              >
                <StatusBadge tone={statusTone(check.status)}>
                  {statusLabel(check.status, t)}
                </StatusBadge>
                <span>
                  {CHECK_KEY[check.id]
                    ? t(CHECK_KEY[check.id] as MsgKey)
                    : check.id}
                </span>
              </li>
            ))}
          </ul>
          <p className="text-[10px] leading-relaxed text-ink-subtle">
            {t("paos.evalMetricLedger", data.metrics.ledger)} ·{" "}
            {t("paos.evalMetricMemory", {
              active: data.metrics.memory.active_trusted,
              candidates: data.metrics.memory.untrusted_candidates,
            })}
          </p>
          {data.metrics.value && (
            <p className="text-[10px] leading-relaxed text-ink-subtle">
              {t("paos.evalMetricValue", {
                up: data.metrics.value.answers.up,
                down: data.metrics.value.answers.down,
                helpful: data.metrics.value.memory.helpful,
                used: data.metrics.value.memory.active_used,
                contested: data.metrics.value.memory.contested_negative,
              })}
            </p>
          )}
          <p className="text-[10px] leading-relaxed text-ink-subtle">
            {t("paos.evalMetricCharter", {
              revision: data.metrics.charter.revision,
            })}{" "}
            ·{" "}
            {t("paos.evalMetricContracts", {
              owned: data.metrics.contracts.owned.total ?? 0,
              received: data.metrics.contracts.received.total ?? 0,
            })}{" "}
            ·{" "}
            {t("paos.evalMetricDelegations", {
              active: data.metrics.agent_delegations.active,
            })}{" "}
            ·{" "}
            {t("paos.evalMetricTasks", {
              total: data.metrics.tasks.total,
              done: data.metrics.tasks.done,
            })}{" "}
            ·{" "}
            {t("paos.evalMetricUnderstanding", {
              active: data.metrics.understanding?.active ?? 0,
              stale: data.metrics.understanding?.stale ?? 0,
            })}
          </p>
        </>
      )}
    </Panel>
  );
}
