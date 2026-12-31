// src/components/ShareContractDisputes.tsx
// 共享合同争议治理：project/agent_task 生效合同内任一侧发起争议、陈述/举证，提供方管理员裁决或发起方管理员撤回。
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  shareAPI,
  type ShareContract,
  type ShareDisputeEntryKind,
  type ShareDisputeKind,
  type ShareDisputeResolution,
  type ShareDisputeStatus,
  type ShareSide,
} from "../api/share";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import { StatusBadge, TextArea } from "./ui";

const DISPUTE_KIND_KEY: Record<ShareDisputeKind, MsgKey> = {
  scope_violation: "share.disputeKindScopeViolation",
  deliverable_quality: "share.disputeKindDeliverableQuality",
  evidence_discrepancy: "share.disputeKindEvidenceDiscrepancy",
  timeline: "share.disputeKindTimeline",
  other: "share.disputeKindOther",
};

const DISPUTE_STATUS_KEY: Record<ShareDisputeStatus, MsgKey> = {
  open: "share.disputeStatusOpen",
  resolved: "share.disputeStatusResolved",
  withdrawn: "share.disputeStatusWithdrawn",
};

const RESOLUTION_KEY: Record<ShareDisputeResolution, MsgKey> = {
  upheld: "share.disputeResolutionUpheld",
  rejected: "share.disputeResolutionRejected",
  settled: "share.disputeResolutionSettled",
};

function statusTone(status: ShareDisputeStatus) {
  if (status === "resolved") return "success" as const;
  if (status === "withdrawn") return "neutral" as const;
  return "warning" as const;
}

function formatTime(raw?: string | null) {
  if (!raw) return "—";
  return raw.replace("T", " ").slice(0, 16);
}

export function ShareContractDisputes({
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
  const side: ShareSide = isOwnerSide ? "owner" : "grantee";
  const [expanded, setExpanded] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [kind, setKind] = useState<ShareDisputeKind>("deliverable_quality");
  const [body, setBody] = useState("");
  const [remedy, setRemedy] = useState("");
  const [entryKind, setEntryKind] = useState<ShareDisputeEntryKind>("statement");
  const [entryBody, setEntryBody] = useState("");
  const [decision, setDecision] = useState<ShareDisputeResolution>("upheld");
  const [resolutionNote, setResolutionNote] = useState("");

  const disputesQ = useQuery({
    queryKey: ["share", "disputes", contract.id],
    queryFn: () => shareAPI.listDisputes(contract.id),
    enabled: expanded,
    staleTime: 5_000,
  });
  const detailQ = useQuery({
    queryKey: ["share", "dispute", contract.id, selectedId],
    queryFn: () => shareAPI.getDispute(contract.id, selectedId as string),
    enabled: expanded && Boolean(selectedId),
    staleTime: 3_000,
  });

  const invalidateList = () =>
    queryClient.invalidateQueries({ queryKey: ["share", "disputes", contract.id] });
  const invalidateDetail = (disputeId?: string | null) => {
    if (disputeId) {
      queryClient.invalidateQueries({
        queryKey: ["share", "dispute", contract.id, disputeId],
      });
    }
  };
  const sideLabel = (value: ShareSide) =>
    t(value === "owner" ? "share.collabSideOwner" : "share.collabSideGrantee");

  const createDispute = useMutation({
    mutationFn: () =>
      shareAPI.createDispute(contract.id, {
        kind,
        body: body.trim(),
        requested_remedy: remedy.trim(),
      }),
    onSuccess: (created) => {
      setBody("");
      setRemedy("");
      setSelectedId(created.id);
      invalidateList();
      toast(t("share.disputeSubmitted"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.disputeActionFailed", { msg: error.message }), "error"),
  });

  const addEntry = useMutation({
    mutationFn: () =>
      shareAPI.addDisputeEntry(contract.id, selectedId as string, {
        kind: entryKind,
        body: entryBody.trim(),
      }),
    onSuccess: () => {
      setEntryBody("");
      invalidateDetail(selectedId);
      invalidateList();
      toast(t("share.disputeEntrySubmitted"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.disputeActionFailed", { msg: error.message }), "error"),
  });

  const resolveDispute = useMutation({
    mutationFn: () =>
      shareAPI.resolveDispute(contract.id, selectedId as string, {
        decision,
        note: resolutionNote.trim(),
      }),
    onSuccess: () => {
      setResolutionNote("");
      invalidateDetail(selectedId);
      invalidateList();
      toast(t("share.disputeResolved"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.disputeResolveFailed", { msg: error.message }), "error"),
  });

  const withdrawDispute = useMutation({
    mutationFn: (disputeId: string) =>
      shareAPI.withdrawDispute(contract.id, disputeId),
    onSuccess: (_data, disputeId) => {
      invalidateDetail(disputeId);
      invalidateList();
      toast(t("share.disputeWithdrawn"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.disputeWithdrawFailed", { msg: error.message }), "error"),
  });

  const disputes = disputesQ.data?.disputes ?? [];
  const counts = disputesQ.data?.counts;
  const detail = detailQ.data;

  return (
    <div className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken/40 px-3 py-2">
      <button
        type="button"
        className="a-btn a-btn-ghost !py-1 text-[11px]"
        onClick={() => setExpanded((value) => !value)}
        aria-expanded={expanded}
      >
        {expanded ? t("share.disputesHide") : t("share.disputesToggle")}
      </button>
      {expanded && (
        <div className="mt-2 space-y-2">
          {counts && (
            <p className="text-[10px] text-ink-subtle">
              {t("share.disputeCounts", counts)}
            </p>
          )}
          {disputesQ.isLoading && (
            <p className="text-[11px] text-ink-subtle">
              {t("share.disputesLoading")}
            </p>
          )}
          {disputesQ.error && (
            <p className="text-[11px] text-danger">
              {t("share.disputesLoadFailed", {
                msg: (disputesQ.error as Error).message,
              })}
            </p>
          )}
          {!disputesQ.isLoading && !disputesQ.error && disputes.length === 0 && (
            <p className="text-[11px] text-ink-subtle">
              {t("share.disputesEmpty")}
            </p>
          )}
          {disputes.length > 0 && (
            <ul className="space-y-1.5">
              {disputes.map((dispute) => {
                const isSelected = selectedId === dispute.id;
                return (
                  <li
                    key={dispute.id}
                    className="rounded-[--radius-sm] border border-line-subtle bg-surface px-2.5 py-2"
                  >
                    <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-ink-subtle">
                      <span className="font-medium text-ink-muted">
                        {t(DISPUTE_KIND_KEY[dispute.kind] ?? "share.disputeKindOther")}
                      </span>
                      <StatusBadge tone={statusTone(dispute.status)}>
                        {t(DISPUTE_STATUS_KEY[dispute.status])}
                      </StatusBadge>
                      <span>
                        {t("share.disputeOpenedBy", {
                          side: sideLabel(dispute.opened_by_side),
                        })}
                      </span>
                      <span>
                        {t("share.disputeEntriesCount", {
                          count: dispute.entries_count ?? 0,
                        })}
                      </span>
                      <span className="ml-auto">
                        {formatTime(dispute.created_at)}
                      </span>
                    </div>
                    <p className="mt-1 whitespace-pre-wrap break-words text-[11px] leading-relaxed text-ink">
                      {dispute.body}
                    </p>
                    {dispute.requested_remedy && (
                      <p className="mt-1 whitespace-pre-wrap break-words text-[10px] leading-relaxed text-ink-muted">
                        {t("share.disputeRemedyShown", {
                          remedy: dispute.requested_remedy,
                        })}
                      </p>
                    )}
                    {dispute.status === "resolved" && dispute.resolution && (
                      <p className="mt-1 whitespace-pre-wrap break-words text-[10px] leading-relaxed text-ink-muted">
                        {t("share.disputeResolutionShown", {
                          resolution: t(
                            RESOLUTION_KEY[dispute.resolution] ??
                              "share.disputeResolutionSettled",
                          ),
                          note: dispute.resolution_note,
                        })}
                      </p>
                    )}
                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        className="a-btn a-btn-outline !py-0.5 text-[10px]"
                        onClick={() =>
                          setSelectedId(isSelected ? null : dispute.id)
                        }
                      >
                        {isSelected
                          ? t("share.disputeHideDetail")
                          : t("share.disputeView")}
                      </button>
                      {dispute.status === "open" &&
                        canManage &&
                        dispute.opened_by_side === side && (
                          <button
                            type="button"
                            className="a-btn a-btn-outline !py-0.5 text-[10px]"
                            disabled={withdrawDispute.isPending}
                            onClick={() => withdrawDispute.mutate(dispute.id)}
                          >
                            {t("share.disputeWithdraw")}
                          </button>
                        )}
                    </div>
                    {isSelected && (
                      <div className="mt-2 space-y-2 border-t border-line-subtle pt-2">
                        {detailQ.isLoading && (
                          <p className="text-[11px] text-ink-subtle">
                            {t("share.disputesLoading")}
                          </p>
                        )}
                        {detailQ.error && (
                          <p className="text-[11px] text-danger">
                            {t("share.disputesLoadFailed", {
                              msg: (detailQ.error as Error).message,
                            })}
                          </p>
                        )}
                        {detail && detail.id === dispute.id && (
                          <>
                            <div>
                              <p className="text-[10px] font-medium text-ink-muted">
                                {t("share.disputeEntriesTitle", {
                                  count: detail.entries.length,
                                })}
                              </p>
                              {detail.entries.length === 0 ? (
                                <p className="text-[11px] text-ink-subtle">
                                  {t("share.disputeEntriesEmpty")}
                                </p>
                              ) : (
                                <ul className="mt-1 space-y-1">
                                  {detail.entries.map((entry) => (
                                    <li
                                      key={entry.id}
                                      className="rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5 text-[11px]"
                                    >
                                      <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-ink-subtle">
                                        <span className="font-medium text-ink-muted">
                                          {sideLabel(entry.author_side)}
                                        </span>
                                        <span>
                                          {t(
                                            entry.kind === "evidence"
                                              ? "share.disputeEntryKindEvidence"
                                              : "share.disputeEntryKindStatement",
                                          )}
                                        </span>
                                        <span className="ml-auto">
                                          {formatTime(entry.created_at)}
                                        </span>
                                      </div>
                                      <p className="mt-0.5 whitespace-pre-wrap break-words leading-relaxed text-ink">
                                        {entry.body}
                                      </p>
                                    </li>
                                  ))}
                                </ul>
                              )}
                            </div>
                            {dispute.status === "open" && (
                              <div className="space-y-1.5">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  {(["statement", "evidence"] as const).map(
                                    (value) => (
                                      <button
                                        key={value}
                                        type="button"
                                        className={
                                          entryKind === value
                                            ? "a-btn a-btn-primary !py-0.5 text-[10px]"
                                            : "a-btn a-btn-outline !py-0.5 text-[10px]"
                                        }
                                        onClick={() => setEntryKind(value)}
                                      >
                                        {t(
                                          value === "evidence"
                                            ? "share.disputeEntryKindEvidence"
                                            : "share.disputeEntryKindStatement",
                                        )}
                                      </button>
                                    ),
                                  )}
                                </div>
                                <TextArea
                                  label={t("share.disputeEntryLabel")}
                                  placeholder={t("share.disputeEntryPlaceholder")}
                                  value={entryBody}
                                  maxLength={2000}
                                  onChange={(event) =>
                                    setEntryBody(event.target.value)
                                  }
                                />
                                <button
                                  type="button"
                                  className="a-btn a-btn-primary !py-0.5 text-[10px]"
                                  disabled={addEntry.isPending || !entryBody.trim()}
                                  onClick={() => addEntry.mutate()}
                                >
                                  {addEntry.isPending
                                    ? t("share.disputeEntrySubmitting")
                                    : t("share.disputeEntrySubmit")}
                                </button>
                              </div>
                            )}
                            {dispute.status === "open" &&
                              isOwnerSide &&
                              canManage && (
                                <div className="space-y-1.5 rounded-[--radius-sm] border border-line-subtle bg-surface px-2 py-2">
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    {(
                                      [
                                        "upheld",
                                        "rejected",
                                        "settled",
                                      ] as const
                                    ).map((value) => (
                                      <button
                                        key={value}
                                        type="button"
                                        className={
                                          decision === value
                                            ? "a-btn a-btn-primary !py-0.5 text-[10px]"
                                            : "a-btn a-btn-outline !py-0.5 text-[10px]"
                                        }
                                        onClick={() => setDecision(value)}
                                      >
                                        {t(RESOLUTION_KEY[value])}
                                      </button>
                                    ))}
                                  </div>
                                  <TextArea
                                    label={t("share.disputeResolveLabel")}
                                    placeholder={t(
                                      "share.disputeResolvePlaceholder",
                                    )}
                                    value={resolutionNote}
                                    maxLength={2000}
                                    onChange={(event) =>
                                      setResolutionNote(event.target.value)
                                    }
                                  />
                                  <button
                                    type="button"
                                    className="a-btn a-btn-primary !py-0.5 text-[10px]"
                                    disabled={
                                      resolveDispute.isPending ||
                                      !resolutionNote.trim()
                                    }
                                    onClick={() => resolveDispute.mutate()}
                                  >
                                    {t("share.disputeResolveSubmit")}
                                  </button>
                                </div>
                              )}
                          </>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          <div className="space-y-1.5 rounded-[--radius-sm] border border-line-subtle bg-surface px-2.5 py-2">
            <p className="text-[10px] font-medium text-ink-muted">
              {t("share.disputeOpenedTitle")}
            </p>
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  "deliverable_quality",
                  "scope_violation",
                  "evidence_discrepancy",
                  "timeline",
                  "other",
                ] as const
              ).map((value) => (
                <button
                  key={value}
                  type="button"
                  className={
                    kind === value
                      ? "a-btn a-btn-primary !py-0.5 text-[10px]"
                      : "a-btn a-btn-outline !py-0.5 text-[10px]"
                  }
                  onClick={() => setKind(value)}
                >
                  {t(DISPUTE_KIND_KEY[value])}
                </button>
              ))}
            </div>
            <TextArea
              label={t("share.disputeBodyLabel")}
              placeholder={t("share.disputeBodyPlaceholder")}
              value={body}
              maxLength={2000}
              onChange={(event) => setBody(event.target.value)}
            />
            <TextArea
              label={t("share.disputeRemedyLabel")}
              placeholder={t("share.disputeRemedyPlaceholder")}
              value={remedy}
              maxLength={1000}
              onChange={(event) => setRemedy(event.target.value)}
            />
            <button
              type="button"
              className="a-btn a-btn-primary !py-0.5 text-[10px]"
              disabled={createDispute.isPending || !body.trim()}
              onClick={() => createDispute.mutate()}
            >
              {createDispute.isPending
                ? t("share.disputeSubmitting")
                : t("share.disputeSubmit")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
