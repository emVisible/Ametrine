import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  agentsAPI,
  type A2aOutboundPreview,
  type A2aOutboundRequest,
} from "../../api/agents";
import { useToast } from "../../hooks/useToast";
import type { MsgKey } from "../../i18n";
import { useI18n } from "../../i18n/context";
import { StatusBadge } from "../ui";

const OUTBOUND_STATE_KEY: Record<A2aOutboundRequest["status"], MsgKey> = {
  sent: "agents.a2aOutboundStateSent",
  working: "agents.a2aOutboundStateWorking",
  completed: "agents.a2aOutboundStateCompleted",
  failed: "agents.a2aOutboundStateFailed",
  rejected: "agents.a2aOutboundStateRejected",
  canceled: "agents.a2aOutboundStateCanceled",
};

const OUTBOUND_STATUS_TONE: Record<
  A2aOutboundRequest["status"],
  "neutral" | "accent" | "warning" | "danger" | "success"
> = {
  sent: "accent",
  working: "warning",
  completed: "success",
  failed: "danger",
  rejected: "danger",
  canceled: "neutral",
};

export function A2aOutboundSection() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [cardUrl, setCardUrl] = useState("");
  const [preview, setPreview] = useState<A2aOutboundPreview | null>(null);
  const [selectedTargetId, setSelectedTargetId] = useState("");
  const [messageText, setMessageText] = useState("");

  const targetsQuery = useQuery({
    queryKey: ["a2a-outbound-targets"],
    queryFn: agentsAPI.listA2aOutboundTargets,
  });
  const requestsQuery = useQuery({
    queryKey: ["a2a-outbound-requests"],
    queryFn: () => agentsAPI.listA2aOutboundRequests({ limit: 50 }),
  });
  const targets = targetsQuery.data?.items ?? [];
  const activeTargets = targets.filter((item) => item.status === "active");
  const selectedTarget =
    activeTargets.find((item) => item.id === selectedTargetId) ??
    activeTargets[0] ??
    null;
  const requests = requestsQuery.data?.items ?? [];

  const previewTarget = useMutation({
    mutationFn: (url: string) => agentsAPI.previewA2aOutboundTarget(url),
    onSuccess: (data) => setPreview(data),
    onError: (error: Error) =>
      toast(t("agents.a2aOutboundPreviewFailed", { msg: error.message }), "error"),
  });
  const registerTarget = useMutation({
    mutationFn: (item: A2aOutboundPreview) =>
      agentsAPI.registerA2aOutboundTarget(item.card_url, item.card_sha256),
    onSuccess: () => {
      toast(t("agents.a2aOutboundRegisteredToast"), "success");
      setPreview(null);
      setCardUrl("");
      void queryClient.invalidateQueries({ queryKey: ["a2a-outbound-targets"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aOutboundActionFailed", { msg: error.message }), "error"),
  });
  const checkTarget = useMutation({
    mutationFn: (targetId: string) =>
      agentsAPI.checkA2aOutboundTarget(targetId),
    onSuccess: (data) => {
      toast(
        t(
          data.changed
            ? "agents.a2aOutboundCheckChangedToast"
            : "agents.a2aOutboundCheckActiveToast",
        ),
        data.changed ? "error" : "success",
      );
      void queryClient.invalidateQueries({ queryKey: ["a2a-outbound-targets"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aOutboundActionFailed", { msg: error.message }), "error"),
  });
  const deleteTarget = useMutation({
    mutationFn: (targetId: string) =>
      agentsAPI.deleteA2aOutboundTarget(targetId),
    onSuccess: (_data, targetId) => {
      toast(t("agents.a2aOutboundDeletedToast"), "success");
      if (selectedTargetId === targetId) setSelectedTargetId("");
      void queryClient.invalidateQueries({ queryKey: ["a2a-outbound-targets"] });
      void queryClient.invalidateQueries({ queryKey: ["a2a-outbound-requests"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aOutboundActionFailed", { msg: error.message }), "error"),
  });
  const sendMessage = useMutation({
    mutationFn: (vars: { targetId: string; text: string }) =>
      agentsAPI.sendA2aOutboundMessage(vars.targetId, { text: vars.text }),
    onSuccess: (data) => {
      if (data.status === "failed") {
        toast(
          t("agents.a2aOutboundSendFailed", {
            msg: data.error || data.status,
          }),
          "error",
        );
      } else {
        toast(t("agents.a2aOutboundSentToast"), "success");
        setMessageText("");
      }
      void queryClient.invalidateQueries({ queryKey: ["a2a-outbound-requests"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aOutboundActionFailed", { msg: error.message }), "error"),
  });
  const refreshRequest = useMutation({
    mutationFn: (requestId: string) =>
      agentsAPI.refreshA2aOutboundRequest(requestId),
    onSuccess: () => {
      toast(t("agents.a2aOutboundRefreshedToast"), "success");
      void queryClient.invalidateQueries({ queryKey: ["a2a-outbound-requests"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aOutboundActionFailed", { msg: error.message }), "error"),
  });

  return (
    <div className="space-y-3 rounded-[--radius-xl] border border-line-subtle bg-surface p-3">
      <div>
        <h4 className="text-[12px] font-semibold text-ink">
          {t("agents.a2aOutboundTitle")}
        </h4>
        <p className="text-[11px] leading-relaxed text-ink-subtle">
          {t("agents.a2aOutboundDesc")}
        </p>
      </div>

      <div className="space-y-1.5 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5">
        <p className="font-medium text-ink-muted">
          {t("agents.a2aOutboundTargetsTitle")}
        </p>
        {targetsQuery.error && (
          <p className="text-danger">
            {t("agents.a2aLoadFailed", {
              msg: (targetsQuery.error as Error).message,
            })}
          </p>
        )}
        {targets.length === 0 ? (
          <p className="text-ink-subtle">{t("agents.a2aOutboundTargetsEmpty")}</p>
        ) : (
          <ul className="space-y-1.5">
            {targets.map((target) => (
              <li
                key={target.id}
                className="space-y-1 rounded-[--radius-sm] bg-surface px-2 py-1.5"
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-medium text-ink">{target.name}</span>
                  <StatusBadge
                    tone={target.status === "active" ? "success" : "warning"}
                  >
                    {t(
                      target.status === "active"
                        ? "agents.a2aOutboundStatusActive"
                        : "agents.a2aOutboundStatusChanged",
                    )}
                  </StatusBadge>
                  {target.public_request_intake && (
                    <span className="text-[10px] text-ink-subtle">
                      {t("agents.a2aOutboundIntakeSkill")}
                    </span>
                  )}
                </div>
                <p className="break-all font-mono text-[10px] text-ink-subtle">
                  {target.endpoint_url}
                </p>
                <p className="break-all font-mono text-[10px] text-ink-subtle">
                  {t("agents.a2aOutboundFingerprint", {
                    sha: target.card_sha256.slice(0, 16),
                  })}
                </p>
                <div className="flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                    disabled={checkTarget.isPending}
                    onClick={() => checkTarget.mutate(target.id)}
                  >
                    {t("agents.a2aOutboundCheck")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                    disabled={deleteTarget.isPending}
                    onClick={() => deleteTarget.mutate(target.id)}
                  >
                    {t("agents.a2aOutboundDelete")}
                  </button>
                </div>
                {target.status === "changed" && (
                  <p className="text-[10px] leading-relaxed text-warning">
                    {t("agents.a2aOutboundChangedHint")}
                  </p>
                )}
              </li>
            ))}
          </ul>
        )}

        <div className="space-y-1.5 border-t border-line-subtle pt-1.5">
          <label className="block text-[11px] text-ink-muted">
            {t("agents.a2aOutboundCardUrlLabel")}
            <input
              className="a-input mt-1 w-full font-mono text-[11px]"
              value={cardUrl}
              onChange={(event) => setCardUrl(event.target.value)}
              placeholder={t("agents.a2aOutboundCardUrlPlaceholder")}
              maxLength={1024}
            />
          </label>
          <button
            type="button"
            className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
            disabled={previewTarget.isPending || !cardUrl.trim()}
            onClick={() => previewTarget.mutate(cardUrl.trim())}
          >
            {t("agents.a2aOutboundPreview")}
          </button>
          {preview && (
            <div className="space-y-1 rounded-[--radius-sm] bg-surface px-2 py-1.5 text-[11px]">
              <p className="font-medium text-ink">{preview.name}</p>
              {preview.description && (
                <p className="text-ink-muted">{preview.description}</p>
              )}
              <p className="break-all font-mono text-[10px] text-ink-subtle">
                {preview.endpoint_url}
              </p>
              <p className="break-all font-mono text-[10px] text-ink-subtle">
                {t("agents.a2aOutboundFingerprint", {
                  sha: preview.card_sha256,
                })}
              </p>
              {preview.public_request_intake && (
                <p className="text-[10px] text-ink-subtle">
                  {t("agents.a2aOutboundIntakeSkill")}
                </p>
              )}
              <button
                type="button"
                className="a-btn a-btn-primary !px-2 !py-0.5 text-[10px]"
                disabled={registerTarget.isPending}
                onClick={() => registerTarget.mutate(preview)}
              >
                {t("agents.a2aOutboundRegister")}
              </button>
            </div>
          )}
        </div>
      </div>

      <div className="space-y-1.5 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5">
        <p className="font-medium text-ink-muted">
          {t("agents.a2aOutboundSendTitle")}
        </p>
        {activeTargets.length === 0 ? (
          <p className="text-ink-subtle">{t("agents.a2aOutboundNoTarget")}</p>
        ) : (
          <>
            <select
              className="a-input w-full text-[11px]"
              value={selectedTarget?.id ?? ""}
              onChange={(event) => setSelectedTargetId(event.target.value)}
              aria-label={t("agents.a2aOutboundSendTitle")}
            >
              {activeTargets.map((target) => (
                <option key={target.id} value={target.id}>
                  {target.name}
                </option>
              ))}
            </select>
            <textarea
              className="a-input w-full text-[11px]"
              rows={2}
              value={messageText}
              onChange={(event) => setMessageText(event.target.value)}
              placeholder={t("agents.a2aOutboundMessagePlaceholder")}
              maxLength={2000}
            />
            <button
              type="button"
              className="a-btn a-btn-primary !px-2 !py-0.5 text-[10px]"
              disabled={
                sendMessage.isPending ||
                !selectedTarget ||
                !messageText.trim()
              }
              onClick={() => {
                if (!selectedTarget) return;
                sendMessage.mutate({
                  targetId: selectedTarget.id,
                  text: messageText.trim(),
                });
              }}
            >
              {t("agents.a2aOutboundSend")}
            </button>
          </>
        )}
      </div>

      <div className="space-y-1.5 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5">
        <p className="font-medium text-ink-muted">
          {t("agents.a2aOutboundRequestsTitle")}
        </p>
        {requestsQuery.error && (
          <p className="text-danger">
            {t("agents.a2aLoadFailed", {
              msg: (requestsQuery.error as Error).message,
            })}
          </p>
        )}
        {requests.length === 0 ? (
          <p className="text-ink-subtle">{t("agents.a2aOutboundRequestsEmpty")}</p>
        ) : (
          <ul className="space-y-1.5">
            {requests.map((item) => (
              <li
                key={item.id}
                className="space-y-1 rounded-[--radius-sm] bg-surface px-2 py-1.5"
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-medium text-ink">
                    {item.target_name || item.target_id.slice(0, 8)}
                  </span>
                  <StatusBadge tone={OUTBOUND_STATUS_TONE[item.status] ?? "neutral"}>
                    {t(OUTBOUND_STATE_KEY[item.status] ?? "agents.a2aOutboundStateSent")}
                  </StatusBadge>
                  {item.remote_task_id && (
                    <span className="font-mono text-[10px] text-ink-subtle">
                      {t("agents.a2aOutboundRemoteTask", {
                        id: item.remote_task_id.slice(0, 16),
                      })}
                    </span>
                  )}
                  <button
                    type="button"
                    className="a-btn a-btn-outline ml-auto !px-2 !py-0.5 text-[10px]"
                    disabled={refreshRequest.isPending}
                    onClick={() => refreshRequest.mutate(item.id)}
                  >
                    {t("agents.a2aOutboundRefresh")}
                  </button>
                </div>
                <p className="whitespace-pre-wrap break-words text-[11px] leading-relaxed text-ink-muted">
                  {item.text}
                </p>
                {item.response_text && (
                  <div className="space-y-0.5 rounded-[--radius-sm] border border-line-subtle bg-surface-sunken px-2 py-1">
                    <span className="text-[10px] text-warning">
                      {t("agents.a2aOutboundUntrusted")}
                    </span>
                    <p className="whitespace-pre-wrap break-words text-[11px] leading-relaxed text-ink-muted">
                      {item.response_text}
                    </p>
                  </div>
                )}
                {item.error && (
                  <p className="break-words text-[10px] text-danger">{item.error}</p>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
