// src/components/ShareContractProposals.tsx
// 项目协作提案：接收方通过写令牌提交，提供方管理员采纳/拒绝（采纳后写入项目状态）。
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  shareAPI,
  type ShareContract,
  type ShareProposalKind,
  type ShareProposalStatus,
} from "../api/share";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import { StatusBadge } from "./ui";

const KIND_KEY: Record<ShareProposalKind, MsgKey> = {
  decision: "share.proposalKindDecision",
  constraint: "share.proposalKindConstraint",
  open_loop: "share.proposalKindOpenLoop",
  next_step: "share.proposalKindNextStep",
  note: "share.proposalKindNote",
};

const STATUS_KEY: Record<ShareProposalStatus, MsgKey> = {
  open: "share.proposalStatusOpen",
  accepted: "share.proposalStatusAccepted",
  declined: "share.proposalStatusDeclined",
};

function statusTone(status: ShareProposalStatus) {
  if (status === "accepted") return "success" as const;
  if (status === "declined") return "danger" as const;
  return "warning" as const;
}

function formatTime(raw?: string | null) {
  if (!raw) return "—";
  return raw.replace("T", " ").slice(0, 16);
}

export function ShareContractProposals({
  contract,
  canManage,
  isOwnerSide,
}: {
  contract: ShareContract;
  canManage: boolean;
  isOwnerSide: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [expanded, setExpanded] = useState(false);

  const proposalsQ = useQuery({
    queryKey: ["share", "proposals", contract.id],
    queryFn: () => shareAPI.listProposals(contract.id),
    enabled: expanded,
    staleTime: 5_000,
  });

  const resolve = useMutation({
    mutationFn: (vars: {
      proposalId: string;
      decision: "accepted" | "declined";
    }) => shareAPI.resolveProposal(contract.id, vars.proposalId, vars.decision),
    onSuccess: (_data, vars) => {
      queryClient.invalidateQueries({
        queryKey: ["share", "proposals", contract.id],
      });
      toast(
        t(
          vars.decision === "accepted"
            ? "share.proposalAccepted"
            : "share.proposalDeclined",
        ),
        "success",
      );
    },
    onError: (error: Error) =>
      toast(t("share.proposalActionFailed", { msg: error.message }), "error"),
  });

  const proposals = proposalsQ.data?.proposals ?? [];

  return (
    <div className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken/40 px-3 py-2">
      <button
        type="button"
        className="a-btn a-btn-ghost !py-1 text-[11px]"
        onClick={() => setExpanded((value) => !value)}
        aria-expanded={expanded}
      >
        {expanded ? t("share.proposalsHide") : t("share.proposalsToggle")}
      </button>
      {expanded && (
        <div className="mt-2 space-y-2">
          {proposalsQ.isLoading && (
            <p className="text-[11px] text-ink-subtle">
              {t("share.proposalsLoading")}
            </p>
          )}
          {proposalsQ.error && (
            <p className="text-[11px] text-danger">
              {t("share.proposalsLoadFailed", {
                msg: (proposalsQ.error as Error).message,
              })}
            </p>
          )}
          {!proposalsQ.isLoading && !proposalsQ.error && proposals.length === 0 && (
            <p className="text-[11px] text-ink-subtle">
              {t("share.proposalsEmpty")}
            </p>
          )}
          {proposals.length > 0 && (
            <ul className="space-y-1.5">
              {proposals.map((proposal) => (
                <li
                  key={proposal.id}
                  className="rounded-[--radius-sm] border border-line-subtle bg-surface px-2.5 py-2"
                >
                  <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-ink-subtle">
                    <span className="font-medium text-ink-muted">
                      {t(KIND_KEY[proposal.kind] ?? "share.proposalKindNote")}
                    </span>
                    <StatusBadge tone={statusTone(proposal.status)}>
                      {t(STATUS_KEY[proposal.status])}
                    </StatusBadge>
                    {proposal.applied_log_id != null && (
                      <span>
                        {t("share.proposalAppliedLog", {
                          id: proposal.applied_log_id,
                        })}
                      </span>
                    )}
                    <span className="ml-auto">
                      {formatTime(proposal.created_at)}
                    </span>
                  </div>
                  <p className="mt-1 whitespace-pre-wrap break-words text-[11px] leading-relaxed text-ink">
                    {proposal.text}
                  </p>
                  {isOwnerSide &&
                    canManage &&
                    proposal.status === "open" && (
                      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          className="a-btn a-btn-primary !py-0.5 text-[10px]"
                          disabled={resolve.isPending}
                          onClick={() =>
                            resolve.mutate({
                              proposalId: proposal.id,
                              decision: "accepted",
                            })
                          }
                        >
                          {t("share.proposalAccept")}
                        </button>
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-0.5 text-[10px]"
                          disabled={resolve.isPending}
                          onClick={() =>
                            resolve.mutate({
                              proposalId: proposal.id,
                              decision: "declined",
                            })
                          }
                        >
                          {t("share.proposalDecline")}
                        </button>
                      </div>
                    )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
