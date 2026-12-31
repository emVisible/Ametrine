import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  agentsAPI,
  type AgentCard,
  type AgentDelegation,
  type AgentDelegationIssued,
} from "../../api/agents";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import { paStageKey } from "../../utils/pa";
import { ErrorNotice } from "../chat";
import { A2aOutboundSection } from "./A2aOutboundSection";
import { Loading, StatusBadge } from "../ui";

export const A2A_REQUESTS_POLL_MS = 15_000;

const TTL_OPTIONS: { seconds: number; key: MsgKey }[] = [
  { seconds: 900, key: "agents.ttl15m" },
  { seconds: 1800, key: "agents.ttl30m" },
  { seconds: 3600, key: "agents.ttl1h" },
  { seconds: 7200, key: "agents.ttl2h" },
];

function shortId(value?: string | null): string {
  return value ? value.slice(0, 8) : "—";
}

function DelegationForm({
  agent,
  onIssued,
}: {
  agent: AgentCard;
  onIssued: (issued: AgentDelegationIssued) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [scopes, setScopes] = useState<string[]>([agent.allowed_scopes[0] || ""]);
  const [ttl, setTtl] = useState(Math.min(3600, agent.max_ttl_seconds));
  const [sessionId, setSessionId] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);

  const toggleScope = (scope: string) => {
    setScopes((current) =>
      current.includes(scope)
        ? current.filter((item) => item !== scope)
        : [...current, scope],
    );
  };
  const issue = useMutation({
    mutationFn: () =>
      agentsAPI.issueDelegation(agent.id, {
        scopes,
        ttl_seconds: ttl,
        session_id: sessionId.trim() || null,
        reason: reason.trim(),
      }),
    onSuccess: (issued) => {
      setError(null);
      setReason("");
      onIssued(issued);
      toast(t("agents.issuedToast"), "success");
      void queryClient.invalidateQueries({ queryKey: ["agents"] });
    },
    onError: (err: Error) => setError(err.message),
  });

  return (
    <div className="space-y-2.5 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/40 p-3">
      <p className="text-[11px] font-medium text-ink-muted">{t("agents.issueTitle")}</p>
      <fieldset>
        <legend className="text-[10px] text-ink-subtle">{t("agents.issueScopes")}</legend>
        <div className="mt-1 flex flex-wrap gap-2">
          {agent.allowed_scopes.map((scope) => (
            <label
              key={scope}
              className="inline-flex items-center gap-1 rounded-full border border-line-subtle bg-surface px-2 py-0.5 text-[10px] text-ink-muted"
            >
              <input
                type="checkbox"
                checked={scopes.includes(scope)}
                onChange={() => toggleScope(scope)}
              />
              <span className="font-mono">{scope}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="block text-[10px] text-ink-subtle">
          {t("agents.issueTtl")}
          <select
            className="a-input mt-1 !py-1 text-[11px]"
            value={ttl}
            onChange={(event) => setTtl(Number(event.target.value))}
          >
            {TTL_OPTIONS.filter((item) => item.seconds <= agent.max_ttl_seconds).map(
              (item) => (
                <option key={item.seconds} value={item.seconds}>
                  {t(item.key)}
                </option>
              ),
            )}
          </select>
        </label>
        <label className="block text-[10px] text-ink-subtle">
          {t("agents.issueSession")}
          <input
            className="a-input mt-1 !py-1 font-mono text-[11px]"
            value={sessionId}
            maxLength={128}
            placeholder={t("agents.issueSessionPlaceholder")}
            onChange={(event) => setSessionId(event.target.value)}
          />
        </label>
      </div>
      <label className="block text-[10px] text-ink-subtle">
        {t("agents.issueReason")}
        <input
          className="a-input mt-1 !py-1 text-[11px]"
          value={reason}
          maxLength={200}
          placeholder={t("agents.issueReasonPlaceholder")}
          onChange={(event) => setReason(event.target.value)}
        />
      </label>
      {error && <ErrorNotice message={error} />}
      <div className="flex justify-end">
        <button
          type="button"
          className="a-btn a-btn-primary !py-1 text-[11px]"
          disabled={scopes.length === 0 || issue.isPending}
          onClick={() => issue.mutate()}
        >
          {issue.isPending ? t("agents.issuing") : t("agents.issueSubmit")}
        </button>
      </div>
    </div>
  );
}

function IssuedTokenBox({ issued, onDismiss }: { issued: AgentDelegationIssued; onDismiss: () => void }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(issued.token);
      toast(t("agents.copied"), "success");
    } catch {
      toast(t("agents.copyFailed"), "error");
    }
  };
  return (
    <div className="space-y-2 rounded-[--radius-lg] border border-accent-border/70 bg-accent-soft/30 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-[11px] font-medium text-ink">{t("agents.issuedTitle")}</p>
        <StatusBadge tone="accent">{shortId(issued.jti)}</StatusBadge>
        <button
          type="button"
          className="a-btn a-btn-ghost ml-auto !px-2 !py-0.5 text-[10px]"
          onClick={() => void copy()}
        >
          {t("agents.issuedCopy")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
          onClick={onDismiss}
        >
          {t("agents.issuedDismiss")}
        </button>
      </div>
      <p className="text-[10px] leading-relaxed text-ink-subtle">{t("agents.issuedHint")}</p>
      <textarea
        readOnly
        className="h-20 w-full resize-none rounded-[--radius-md] border border-line-subtle bg-surface px-2 py-1.5 font-mono text-[10px] text-ink-muted"
        value={issued.token}
      />
    </div>
  );
}

function DelegationRow({
  delegation,
  busy,
  onRevoke,
}: {
  delegation: AgentDelegation;
  busy: boolean;
  onRevoke: (jti: string) => void;
}) {
  const { t } = useI18n();
  const tone =
    delegation.status === "active"
      ? "success"
      : delegation.status === "revoked"
        ? "danger"
        : "neutral";
  return (
    <li className="px-3 py-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="font-mono text-[10px] text-ink-subtle">{shortId(delegation.jti)}</span>
        <StatusBadge tone={tone}>
          {t(`agents.status_${delegation.status}` as MsgKey)}
        </StatusBadge>
        {delegation.scopes.map((scope) => (
          <span
            key={scope}
            className="rounded-full border border-line-subtle bg-surface px-1.5 text-[10px] font-mono text-ink-muted"
          >
            {scope}
          </span>
        ))}
        {delegation.session_id && (
          <span className="font-mono text-[10px] text-ink-subtle">
            {t("agents.sessionBound", { id: shortId(delegation.session_id) })}
          </span>
        )}
        {delegation.expires_at && (
          <span className="ml-auto text-[10px] text-ink-subtle tnum">
            {t("agents.expiresAt", { at: delegation.expires_at.slice(0, 16).replace("T", " ") })}
          </span>
        )}
        {delegation.status === "active" && (
          <button
            type="button"
            className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px] text-danger"
            disabled={busy}
            onClick={() => onRevoke(delegation.jti)}
          >
            {t("agents.revoke")}
          </button>
        )}
      </div>
      <div className="mt-1 flex flex-wrap gap-x-3 text-[10px] text-ink-subtle">
        {delegation.parent_jti && (
          <span>{t("agents.parent", { id: shortId(delegation.parent_jti) })}</span>
        )}
        {delegation.reason && <span>{delegation.reason}</span>}
        {delegation.revoke_reason && delegation.status === "revoked" && (
          <span>{delegation.revoke_reason}</span>
        )}
      </div>
    </li>
  );
}

export function AgentsPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [includeRevoked, setIncludeRevoked] = useState(false);
  const [issued, setIssued] = useState<AgentDelegationIssued | null>(null);

  const agentsQuery = useQuery({
    queryKey: ["agents"],
    queryFn: agentsAPI.list,
  });
  const items = useMemo(() => agentsQuery.data?.items ?? [], [agentsQuery.data]);
  const selected = useMemo(
    () => items.find((item) => item.id === selectedId) ?? items[0] ?? null,
    [items, selectedId],
  );
  const delegationsQuery = useQuery({
    queryKey: ["agents", selected?.id ?? "none", "delegations", includeRevoked],
    queryFn: () => agentsAPI.listDelegations(selected!.id, includeRevoked),
    enabled: Boolean(selected),
  });
  const delegations = delegationsQuery.data?.items ?? [];
  const activeCount = delegations.filter((item) => item.status === "active").length;
  const publicationsQuery = useQuery({
    queryKey: ["a2a-publications"],
    queryFn: agentsAPI.listA2aPublications,
  });
  const selectedPublication = (publicationsQuery.data?.items ?? []).find(
    (item) => item.agent_id === selected?.id,
  );
  const publishA2a = useMutation({
    mutationFn: (agentId: string) => agentsAPI.publishA2a(agentId),
    onSuccess: () => {
      toast(t("agents.a2aPublishedToast"), "success");
      void queryClient.invalidateQueries({ queryKey: ["a2a-publications"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aActionFailed", { msg: error.message }), "error"),
  });
  const disableA2a = useMutation({
    mutationFn: (publicationId: string) =>
      agentsAPI.disableA2aPublication(publicationId),
    onSuccess: () => {
      toast(t("agents.a2aUnpublishedToast"), "success");
      void queryClient.invalidateQueries({ queryKey: ["a2a-publications"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aActionFailed", { msg: error.message }), "error"),
  });
  const copyA2aCard = async () => {
    if (!selectedPublication?.card_url) return;
    try {
      await navigator.clipboard.writeText(selectedPublication.card_url);
      toast(t("agents.a2aCopied"), "success");
    } catch {
      toast(t("agents.copyFailed"), "error");
    }
  };
  const requestsQuery = useQuery({
    queryKey: ["a2a-requests", selectedPublication?.public_id ?? "none"],
    queryFn: () =>
      agentsAPI.listA2aRequests({
        status: "pending",
        public_id: selectedPublication!.public_id,
      }),
    enabled: Boolean(selectedPublication?.enabled && selectedPublication?.allow_requests),
    refetchInterval: A2A_REQUESTS_POLL_MS,
  });
  const pendingRequests = requestsQuery.data?.items ?? [];
  const dispatchedQuery = useQuery({
    queryKey: [
      "a2a-requests",
      selectedPublication?.public_id ?? "none",
      "dispatched",
    ],
    queryFn: () =>
      agentsAPI.listA2aRequests({
        status: "dispatched",
        public_id: selectedPublication!.public_id,
      }),
    enabled: Boolean(selectedPublication?.enabled && selectedPublication?.allow_requests),
    refetchInterval: A2A_REQUESTS_POLL_MS,
  });
  const dispatchedRequests = dispatchedQuery.data?.items ?? [];
  const requestCounts =
    requestsQuery.data?.counts ?? dispatchedQuery.data?.counts;
  const toggleIntake = useMutation({
    mutationFn: (allowRequests: boolean) =>
      agentsAPI.updateA2aPublication(selectedPublication!.id, {
        allow_requests: allowRequests,
      }),
    onSuccess: (updated) => {
      toast(
        t(
          updated.allow_requests
            ? "agents.a2aIntakeEnableToast"
            : "agents.a2aIntakeDisableToast",
        ),
        "success",
      );
      void queryClient.invalidateQueries({ queryKey: ["a2a-publications"] });
      void queryClient.invalidateQueries({ queryKey: ["a2a-requests"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aActionFailed", { msg: error.message }), "error"),
  });
  const dispatchRequest = useMutation({
    mutationFn: (requestId: string) => agentsAPI.dispatchA2aRequest(requestId),
    onSuccess: () => {
      toast(t("agents.a2aRequestDispatchedToast"), "success");
      void queryClient.invalidateQueries({ queryKey: ["a2a-requests"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aRequestDispatchFailed", { msg: error.message }), "error"),
  });
  const startRequest = useMutation({
    mutationFn: (requestId: string) => agentsAPI.startA2aRequest(requestId),
    onSuccess: (updated) => {
      toast(
        t(
          updated.pa_task_stage === "queued"
            ? "agents.a2aRequestQueuedToast"
            : "agents.a2aRequestStartedToast",
        ),
        "success",
      );
      void queryClient.invalidateQueries({ queryKey: ["a2a-requests"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aRequestStartFailed", { msg: error.message }), "error"),
  });
  const decideRequest = useMutation({
    mutationFn: (vars: { id: string; action: "accept" | "reject" }) =>
      vars.action === "accept"
        ? agentsAPI.acceptA2aRequest(vars.id)
        : agentsAPI.rejectA2aRequest(vars.id),
    onSuccess: (_data, vars) => {
      toast(
        t(
          vars.action === "accept"
            ? "agents.a2aRequestAcceptedToast"
            : "agents.a2aRequestRejectedToast",
        ),
        "success",
      );
      void queryClient.invalidateQueries({ queryKey: ["a2a-requests"] });
    },
    onError: (error: Error) =>
      toast(t("agents.a2aRequestActionFailed", { msg: error.message }), "error"),
  });

  const revoke = useMutation({
    mutationFn: (jti: string) => agentsAPI.revokeDelegation(selected!.id, jti),
    onSuccess: () => {
      toast(t("agents.revokedToast"), "success");
      void queryClient.invalidateQueries({ queryKey: ["agents"] });
    },
    onError: (error: Error) => toast(t("agents.actionFailed", { msg: error.message }), "error"),
  });
  const copyMcpEndpoint = async () => {
    if (!selected?.mcp?.endpoint) return;
    try {
      await navigator.clipboard.writeText(selected.mcp.endpoint);
      toast(t("agents.mcpCopied"), "success");
    } catch {
      toast(t("agents.copyFailed"), "error");
    }
  };
  const revokeAll = useMutation({
    mutationFn: () => agentsAPI.revokeAllDelegations(selected!.id),
    onSuccess: (result) => {
      toast(t("agents.revokedAllToast", { n: result.revoked }), "success");
      void queryClient.invalidateQueries({ queryKey: ["agents"] });
    },
    onError: (error: Error) => toast(t("agents.actionFailed", { msg: error.message }), "error"),
  });

  if (agentsQuery.isLoading) return <Loading />;
  if (agentsQuery.isError) {
    return <ErrorNotice message={(agentsQuery.error as Error).message} onRetry={() => void agentsQuery.refetch()} />;
  }

  return (
    <div className="space-y-4">
      <div className="grid gap-4 xl:grid-cols-[minmax(0,0.9fr)_minmax(0,1.3fr)]">
        <section className="space-y-2">
          <h3 className="a-section-title">{t("agents.cardsTitle")}</h3>
          <ul className="divide-y divide-line-subtle overflow-hidden rounded-[--radius-xl] border border-line-subtle bg-surface">
            {items.map((agent) => {
              const active = agent.id === selected?.id;
              return (
                <li key={agent.id}>
                  <button
                    type="button"
                    className={`flex w-full items-start gap-2 px-3 py-2.5 text-left transition-ui ${
                      active ? "bg-accent-soft/60" : "hover:bg-surface-sunken"
                    }`}
                    onClick={() => {
                      setSelectedId(agent.id);
                      setIssued(null);
                    }}
                  >
                    <span className="min-w-0 flex-1">
                      <span className="flex flex-wrap items-center gap-1.5 text-[12px] font-medium text-ink">
                        {agent.name}
                        <span className="font-mono text-[10px] text-ink-subtle">{agent.id}</span>
                        <StatusBadge tone={agent.status === "active" ? "success" : "neutral"}>
                          {t(agent.status === "active" ? "agents.statusActive" : "agents.statusArchived")}
                        </StatusBadge>
                      </span>
                      <span className="mt-0.5 block text-[10px] text-ink-subtle">
                        {t(agent.role === "default" ? "agents.roleDefault" : "agents.roleCompanion")}
                        {" · "}
                        {t("agents.activeDelegations", { n: agent.active_delegations })}
                      </span>
                      {agent.tagline && (
                        <span className="mt-0.5 block truncate text-[10px] text-ink-subtle">
                          {agent.tagline}
                        </span>
                      )}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>

        {selected && (
          <section className="space-y-3">
            <div className="rounded-[--radius-xl] border border-line-subtle bg-surface px-3 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-[12px] font-semibold text-ink">{selected.name}</p>
                <span className="font-mono text-[10px] text-ink-subtle" title={selected.card_sha256}>
                  {t("agents.cardDigest", { digest: selected.card_sha256.slice(0, 12) })}
                </span>
                <span className="ml-auto text-[10px] text-ink-subtle">
                  {t("agents.maxTtl", { seconds: selected.max_ttl_seconds })}
                </span>
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[10px] text-ink-subtle">
                <span>{t("agents.allowedScopes")}</span>
                {selected.allowed_scopes.map((scope) => (
                  <span
                    key={scope}
                    className="rounded-full border border-line-subtle bg-surface-sunken px-1.5 font-mono text-[10px]"
                  >
                    {scope}
                  </span>
                ))}
              </div>
              {selected.mcp && (
                <div className="mt-2 space-y-1 border-t border-line-subtle pt-2 text-[10px] text-ink-subtle">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-ink-muted">{t("agents.mcpTitle")}</span>
                    <code className="rounded bg-surface-sunken px-1.5 py-0.5 font-mono">
                      {selected.mcp.endpoint}
                    </code>
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                      onClick={() => void copyMcpEndpoint()}
                    >
                      {t("agents.mcpCopy")}
                    </button>
                  </div>
                  <p>{t("agents.mcpProtocol", { version: selected.mcp.protocol_version })}</p>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span>{t("agents.mcpTools")}</span>
                    {selected.mcp.tools.map((tool) => (
                      <span
                        key={tool.name}
                        className="rounded-full border border-line-subtle bg-surface-sunken px-1.5 font-mono"
                      >
                        {tool.name} · {tool.required_scope || t("agents.mcpScopeNone")}
                      </span>
                    ))}
                  </div>
                </div>
              )}
              <div className="mt-2 space-y-1 border-t border-line-subtle pt-2 text-[10px] text-ink-subtle">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-ink-muted">
                    {t("agents.a2aTitle")}
                  </span>
                  {selectedPublication && (
                    <StatusBadge
                      tone={selectedPublication.enabled ? "success" : "neutral"}
                    >
                      {t(
                        selectedPublication.enabled
                          ? "agents.a2aPublished"
                          : "agents.a2aDisabled",
                      )}
                    </StatusBadge>
                  )}
                  {selected.status === "active" && !selectedPublication?.enabled && (
                    <button
                      type="button"
                      className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                      disabled={publishA2a.isPending}
                      onClick={() => publishA2a.mutate(selected.id)}
                    >
                      {publishA2a.isPending
                        ? t("agents.a2aPublishing")
                        : t("agents.a2aPublish")}
                    </button>
                  )}
                  {selectedPublication?.enabled && (
                    <>
                      <button
                        type="button"
                        className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                        onClick={() => void copyA2aCard()}
                      >
                        {t("agents.a2aCopyCard")}
                      </button>
                      <button
                        type="button"
                        className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px] text-danger"
                        disabled={disableA2a.isPending}
                        onClick={() =>
                          disableA2a.mutate(selectedPublication.id)
                        }
                      >
                        {t("agents.a2aUnpublish")}
                      </button>
                    </>
                  )}
                </div>
                <p>{t("agents.a2aHint")}</p>
                {publicationsQuery.error && (
                  <p className="text-danger">
                    {t("agents.a2aLoadFailed", {
                      msg: (publicationsQuery.error as Error).message,
                    })}
                  </p>
                )}
                {selectedPublication?.enabled && (
                  <>
                    <p>
                      {t("agents.a2aPublicId", {
                        id: selectedPublication.public_id,
                      })}
                    </p>
                    <p className="break-all font-mono">
                      {t("agents.a2aCardUrl", {
                        url: selectedPublication.card_url,
                      })}
                    </p>
                    <p className="break-all font-mono">
                      {t("agents.a2aRpcUrl", {
                        url: selectedPublication.rpc_url,
                      })}
                    </p>
                    <p>{t("agents.a2aKey", { kid: selectedPublication.key_id })}</p>
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <StatusBadge
                        tone={selectedPublication.allow_requests ? "warning" : "neutral"}
                      >
                        {t(
                          selectedPublication.allow_requests
                            ? "agents.a2aIntakeOn"
                            : "agents.a2aIntakeOff",
                        )}
                      </StatusBadge>
                      <button
                        type="button"
                        className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                        disabled={toggleIntake.isPending}
                        onClick={() =>
                          toggleIntake.mutate(!selectedPublication.allow_requests)
                        }
                      >
                        {selectedPublication.allow_requests
                          ? t("agents.a2aIntakeDisable")
                          : t("agents.a2aIntakeEnable")}
                      </button>
                    </div>
                    <p>{t("agents.a2aIntakeHint")}</p>
                    {selectedPublication.allow_requests && (
                      <div className="space-y-1 rounded-[--radius-sm] border border-line-subtle bg-surface px-2 py-1.5">
                        <p className="font-medium text-ink-muted">
                          {t("agents.a2aRequestsTitle")}
                        </p>
                        {requestCounts && (
                          <p>
                            {t("agents.a2aRequestsCounts", {
                              pending: requestCounts.pending,
                              accepted: requestCounts.accepted,
                              rejected: requestCounts.rejected,
                              dispatched: requestCounts.dispatched,
                            })}
                          </p>
                        )}
                        {requestsQuery.error && (
                          <p className="text-danger">
                            {t("agents.a2aLoadFailed", {
                              msg: (requestsQuery.error as Error).message,
                            })}
                          </p>
                        )}
                        {!requestsQuery.isLoading &&
                          !requestsQuery.error &&
                          pendingRequests.length === 0 && (
                            <p>{t("agents.a2aRequestsEmpty")}</p>
                          )}
                        {pendingRequests.map((request) => (
                          <div
                            key={request.id}
                            className="space-y-1 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="text-ink-subtle">
                                {t("agents.a2aRequestSender", {
                                  sender:
                                    request.sender_label ||
                                    t("agents.a2aUnknownSender"),
                                })}
                              </span>
                              <span className="ml-auto">
                                {request.created_at
                                  ? request.created_at.slice(0, 16).replace("T", " ")
                                  : "—"}
                              </span>
                            </div>
                            <p className="whitespace-pre-wrap break-words text-[11px] leading-relaxed text-ink">
                              {request.text}
                            </p>
                            <div className="flex flex-wrap items-center gap-1.5">
                              <button
                                type="button"
                                className="a-btn a-btn-primary !px-2 !py-0.5 text-[10px]"
                                disabled={decideRequest.isPending}
                                onClick={() =>
                                  decideRequest.mutate({
                                    id: request.id,
                                    action: "accept",
                                  })
                                }
                              >
                                {t("agents.a2aRequestAccept")}
                              </button>
                              <button
                                type="button"
                                className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                                disabled={decideRequest.isPending}
                                onClick={() =>
                                  decideRequest.mutate({
                                    id: request.id,
                                    action: "reject",
                                  })
                                }
                              >
                                {t("agents.a2aRequestReject")}
                              </button>
                              <button
                                type="button"
                                className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                                disabled={dispatchRequest.isPending}
                                onClick={() => dispatchRequest.mutate(request.id)}
                              >
                                {t("agents.a2aRequestDispatch")}
                              </button>
                            </div>
                          </div>
                        ))}
                        {!dispatchedQuery.isLoading &&
                          !dispatchedQuery.error &&
                          dispatchedRequests.length > 0 && (
                            <div className="space-y-1 border-t border-line-subtle pt-1.5">
                              <p className="font-medium text-ink-muted">
                                {t("agents.a2aDispatchedTitle")}
                              </p>
                              {dispatchedRequests.map((request) => (
                                <div
                                  key={request.id}
                                  className="space-y-1 rounded-[--radius-sm] bg-surface px-2 py-1.5"
                                >
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    <span className="text-ink-subtle">
                                      {t("agents.a2aRequestSender", {
                                        sender:
                                          request.sender_label ||
                                          t("agents.a2aUnknownSender"),
                                      })}
                                    </span>
                                    <span className="ml-auto text-[10px] text-ink-subtle">
                                      {request.pa_task_stage
                                        ? t(paStageKey(request.pa_task_stage))
                                        : "—"}
                                    </span>
                                  </div>
                                  <p className="whitespace-pre-wrap break-words text-[11px] leading-relaxed text-ink">
                                    {request.text}
                                  </p>
                                  {request.pa_task_stage === "queued" && (
                                    <div>
                                      <button
                                        type="button"
                                        className="a-btn a-btn-primary !px-2 !py-0.5 text-[10px]"
                                        disabled={startRequest.isPending}
                                        onClick={() => startRequest.mutate(request.id)}
                                      >
                                        {t("agents.a2aRequestStart")}
                                      </button>
                                    </div>
                                  )}
                                </div>
                              ))}
                            </div>
                          )}
                      </div>
                    )}
                  </>
                )}
              </div>
            </div>
            <A2aOutboundSection />

            {issued && (
              <IssuedTokenBox issued={issued} onDismiss={() => setIssued(null)} />
            )}

            {selected.status === "active" ? (
              <DelegationForm key={selected.id} agent={selected} onIssued={setIssued} />
            ) : (
              <p className="rounded-[--radius-lg] border border-line-subtle px-3 py-2 text-[11px] text-ink-subtle">
                {t("agents.archivedHint")}
              </p>
            )}

            <div className="rounded-[--radius-xl] border border-line-subtle bg-surface">
              <div className="flex flex-wrap items-center gap-2 border-b border-line-subtle px-3 py-2">
                <h3 className="text-[11px] font-medium text-ink-muted">
                  {t("agents.delegationsTitle")}
                </h3>
                <label className="ml-auto inline-flex items-center gap-1 text-[10px] text-ink-subtle">
                  <input
                    type="checkbox"
                    checked={includeRevoked}
                    onChange={(event) => setIncludeRevoked(event.target.checked)}
                  />
                  {t("agents.includeRevoked")}
                </label>
                {activeCount > 0 && (
                  <button
                    type="button"
                    className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px] text-danger"
                    disabled={revokeAll.isPending}
                    onClick={() => {
                      if (window.confirm(t("agents.revokeAllConfirm"))) revokeAll.mutate();
                    }}
                  >
                    {t("agents.revokeAll")}
                  </button>
                )}
              </div>
              {delegationsQuery.isLoading ? (
                <p className="px-3 py-3 text-[11px] text-ink-subtle">{t("common.loading")}</p>
              ) : delegationsQuery.isError ? (
                <div className="px-3 py-3">
                  <ErrorNotice
                    message={(delegationsQuery.error as Error).message}
                    onRetry={() => void delegationsQuery.refetch()}
                  />
                </div>
              ) : delegations.length === 0 ? (
                <p className="px-3 py-3 text-[11px] text-ink-subtle">
                  {t("agents.delegationsEmpty")}
                </p>
              ) : (
                <ul className="divide-y divide-line-subtle">
                  {delegations.map((delegation) => (
                    <DelegationRow
                      key={delegation.jti}
                      delegation={delegation}
                      busy={revoke.isPending}
                      onRevoke={(jti) => revoke.mutate(jti)}
                    />
                  ))}
                </ul>
              )}
            </div>
          </section>
        )}
      </div>
    </div>
  );
}
