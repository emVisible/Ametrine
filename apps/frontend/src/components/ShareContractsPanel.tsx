// src/components/ShareContractsPanel.tsx
// 跨租户共享合同（可信本地节点 / e2ee-space）、密钥轮换、密文上传与短时能力令牌。
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  shareAPI,
  type ShareCapabilityResult,
  type ShareContract,
  type ShareContractStatus,
  type ShareMode,
  type ShareAgentTaskAccess,
  type ShareContractProposal,
  type ShareMemoryAccess,
  type ShareProjectAccess,
  type ShareProposalKind,
  type ShareResourceType,
  type ShareTaskInputResult,
} from "../api/share";
import { useCurrentUser } from "../hooks/useAuth";
import { useDatabases } from "../hooks/queries";
import { personalAPI } from "../api/personal";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import { decryptSharePayload, encryptSharePayload } from "../utils/e2eeShare";
import type { MsgKey } from "../i18n";
import {
  EmptyState,
  ErrorState,
  Loading,
  Panel,
  Select,
  StatusBadge,
  TextArea,
  TextInput,
} from "./ui";
import { InfoIcon, KeyIcon, WarningIcon } from "./icons";
import { ShareContractDisputes } from "./ShareContractDisputes";
import { ShareContractNotes } from "./ShareContractNotes";
import { ShareContractProposals } from "./ShareContractProposals";

const STATUS_KEY: Record<ShareContractStatus, MsgKey> = {
  pending: "share.statusPending",
  active: "share.statusActive",
  rejected: "share.statusRejected",
  revoked: "share.statusRevoked",
  expired: "share.statusExpired",
};

function statusTone(status: ShareContractStatus) {
  if (status === "active") return "success" as const;
  if (status === "pending") return "warning" as const;
  if (status === "rejected" || status === "revoked") return "danger" as const;
  return "neutral" as const;
}

function modeLabel(mode: ShareMode, t: (key: MsgKey) => string) {
  return mode === "trusted_local_node"
    ? t("share.modeTrusted")
    : t("share.modeE2ee");
}

function formatTime(raw?: string | null) {
  if (!raw) return "—";
  return raw.replace("T", " ").slice(0, 16);
}

export function ShareContractsPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const { data: me } = useCurrentUser();
  const databases = useDatabases();
  const activeTenant = me?.active_tenant_id ?? me?.tenant_id ?? null;
  const activeRole =
    activeTenant != null
      ? me?.tenant_roles?.[String(activeTenant)]
      : undefined;
  const canManage = activeRole === "owner" || activeRole === "admin";

  const ownedQ = useQuery({
    queryKey: ["share", "contracts", "owned"],
    queryFn: () => shareAPI.list("owned"),
    staleTime: 10_000,
  });
  const receivedQ = useQuery({
    queryKey: ["share", "contracts", "received"],
    queryFn: () => shareAPI.list("received"),
    staleTime: 10_000,
  });

  const [resourceType, setResourceType] = useState<ShareResourceType>("database");
  const [resourceId, setResourceId] = useState("");
  const [artifactId, setArtifactId] = useState("");
  const [projectId, setProjectId] = useState("");
  const [taskId, setTaskId] = useState("");
  const [granteeTenant, setGranteeTenant] = useState("");
  const [mode, setMode] = useState<ShareMode>("trusted_local_node");
  const [scopeMode, setScopeMode] = useState<"read" | "read_write">("read");
  const [wrappedKey, setWrappedKey] = useState("");
  const [e2eePassphrase, setE2eePassphrase] = useState("");
  const [e2eePlaintext, setE2eePlaintext] = useState("");
  const [e2eeCiphertext, setE2eeCiphertext] = useState("");
  const [e2eeError, setE2eeError] = useState("");
  const [encrypting, setEncrypting] = useState(false);
  const [decryptPassphrase, setDecryptPassphrase] = useState("");
  const [decryptError, setDecryptError] = useState<{
    contractId: string;
    message: string;
  } | null>(null);
  const [decryptedPlaintext, setDecryptedPlaintext] = useState<Record<string, string>>({});
  const [rotatingId, setRotatingId] = useState<string | null>(null);
  const [rotateWrappedKey, setRotateWrappedKey] = useState("");
  const [uploadingId, setUploadingId] = useState<string | null>(null);
  const [ciphertext, setCiphertext] = useState("");
  const [issuedCapability, setIssuedCapability] =
    useState<ShareCapabilityResult | null>(null);
  const [sharedProject, setSharedProject] = useState<ShareProjectAccess | null>(
    null,
  );
  const [sharedTask, setSharedTask] = useState<ShareAgentTaskAccess | null>(
    null,
  );
  const [sharedMemory, setSharedMemory] = useState<ShareMemoryAccess | null>(
    null,
  );
  const [memoryIds, setMemoryIds] = useState<string[]>([]);
  const [proposalKind, setProposalKind] = useState<ShareProposalKind>("note");
  const [proposalText, setProposalText] = useState("");
  const [lastProposal, setLastProposal] =
    useState<ShareContractProposal | null>(null);
  const [taskInputText, setTaskInputText] = useState("");
  const [taskInputRequestId, setTaskInputRequestId] = useState("");
  const [lastTaskInput, setLastTaskInput] =
    useState<ShareTaskInputResult | null>(null);
  const memoryCandidatesQ = useQuery({
    queryKey: ["share", "memory-candidates"],
    queryFn: () =>
      personalAPI.memoryItems({ status: "active", space: "user_core", limit: 100 }),
    enabled: resourceType === "memory",
    staleTime: 10_000,
  });
  const eligibleMemories = (memoryCandidatesQ.data?.items ?? []).filter(
    (item) => item.trust_level === "trusted" && !item.tainted,
  );

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["share", "contracts"] });
    queryClient.invalidateQueries({ queryKey: ["knowledge", "databases"] });
  };

  const create = useMutation({
    mutationFn: async () => {
      const created = await shareAPI.create({
        grantee_tenant_id: Number(granteeTenant),
        resource_type: resourceType,
        resource_id:
          resourceType === "artifact"
            ? artifactId.trim()
            : resourceType === "project"
              ? projectId.trim()
              : resourceType === "agent_task"
                ? taskId.trim()
                : resourceType === "memory"
                  ? String(activeTenant ?? "")
                  : resourceId,
        mode:
          resourceType === "artifact" ||
          resourceType === "project" ||
          resourceType === "agent_task" ||
          resourceType === "memory"
            ? "trusted_local_node"
            : mode,
        scopes:
          resourceType === "artifact" || resourceType === "memory"
            ? ["read"]
            : scopeMode === "read_write"
              ? ["read", "write"]
              : ["read"],
        wrapped_key:
          resourceType === "database" && mode === "e2ee_space"
            ? wrappedKey.trim()
            : undefined,
        meta:
          resourceType === "memory" && memoryIds.length > 0
            ? { memory_ids: memoryIds }
            : undefined,
      });
      if (
        resourceType === "database" &&
        mode === "e2ee_space" &&
        e2eeCiphertext.trim()
      ) {
        try {
          await shareAPI.uploadCiphertext(created.id, e2eeCiphertext.trim());
        } catch (err) {
          return {
            created,
            uploadFailed: true as const,
            uploadError: err instanceof Error ? err.message : "error",
            pendingCiphertext: e2eeCiphertext.trim(),
          };
        }
      }
      return { created, uploadFailed: false as const };
    },
    onSuccess: (result) => {
      setWrappedKey("");
      setE2eePassphrase("");
      setE2eePlaintext("");
      setE2eeCiphertext("");
      setE2eeError("");
      setGranteeTenant("");
      setResourceId("");
      setArtifactId("");
      setProjectId("");
      setTaskId("");
      setMemoryIds([]);
      invalidate();
      if (result.uploadFailed) {
        setUploadingId(result.created.id);
        setCiphertext(result.pendingCiphertext);
        toast(
          t("share.createdUploadFailed", { msg: result.uploadError }),
          "error",
        );
      } else {
        toast(t("share.created"), "success");
      }
    },
    onError: (error: Error) =>
      toast(t("share.createFailed", { msg: error.message }), "error"),
  });

  const accept = useMutation({
    mutationFn: (id: string) => shareAPI.accept(id),
    onSuccess: () => {
      invalidate();
      toast(t("share.accepted"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.actionFailed", { msg: error.message }), "error"),
  });

  const reject = useMutation({
    mutationFn: (id: string) => shareAPI.reject(id),
    onSuccess: () => {
      invalidate();
      toast(t("share.rejected"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.actionFailed", { msg: error.message }), "error"),
  });

  const revoke = useMutation({
    mutationFn: (id: string) => shareAPI.revoke(id),
    onSuccess: () => {
      invalidate();
      toast(t("share.revoked"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.actionFailed", { msg: error.message }), "error"),
  });

  const rotate = useMutation({
    mutationFn: (vars: { id: string; wrapped?: string }) =>
      shareAPI.rotateKey(vars.id, vars.wrapped),
    onSuccess: () => {
      setRotatingId(null);
      setRotateWrappedKey("");
      invalidate();
      toast(t("share.rotateDone"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.actionFailed", { msg: error.message }), "error"),
  });

  const upload = useMutation({
    mutationFn: (vars: { id: string; ciphertext: string }) =>
      shareAPI.uploadCiphertext(vars.id, vars.ciphertext),
    onSuccess: () => {
      setUploadingId(null);
      setCiphertext("");
      invalidate();
      toast(t("share.ciphertextDone"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.actionFailed", { msg: error.message }), "error"),
  });

  const prepareE2eePayload = async () => {
    setE2eeError("");
    setEncrypting(true);
    try {
      const result = await encryptSharePayload(e2eePlaintext, e2eePassphrase);
      setWrappedKey(result.wrappedKey);
      setE2eeCiphertext(result.ciphertext);
      toast(t("share.e2eeEncryptedToast"), "success");
    } catch (err) {
      const message = err instanceof Error ? err.message : "error";
      setE2eeError(message);
      toast(t("share.e2eeEncryptFailed", { msg: message }), "error");
    } finally {
      setEncrypting(false);
    }
  };

  const decryptE2ee = useMutation({
    mutationFn: async (vars: { contractId: string; passphrase: string }) => {
      const capability = await shareAPI.issueCapability(vars.contractId);
      const key = await shareAPI.accessKey(vars.contractId, capability.token);
      const content = await shareAPI.accessContent(vars.contractId, capability.token);
      if (!key.opaque || !key.wrapped_key) {
        throw new Error(t("share.e2eeNotOpaque"));
      }
      const plaintext = await decryptSharePayload(
        content.ciphertext,
        key.wrapped_key,
        vars.passphrase,
      );
      return { contractId: vars.contractId, plaintext, capability };
    },
    onSuccess: ({ contractId, plaintext, capability }) => {
      setDecryptedPlaintext((prev) => ({ ...prev, [contractId]: plaintext }));
      setIssuedCapability(capability);
      setDecryptPassphrase("");
      setDecryptError(null);
      toast(t("share.e2eeDecryptDone"), "success");
    },
    onError: (error: Error, vars) => {
      setDecryptError({ contractId: vars.contractId, message: error.message });
      toast(t("share.e2eeDecryptFailed", { msg: error.message }), "error");
    },
  });

  const downloadArtifact = useMutation({
    mutationFn: (vars: { id: string; token: string }) =>
      shareAPI.downloadArtifact(vars.id, vars.token),
    onSuccess: (blob, vars) => {
      const contract = [...(ownedQ.data ?? []), ...(receivedQ.data ?? [])].find(
        (item) => item.id === vars.id,
      );
      const rawTitle =
        typeof contract?.meta?.artifact_title === "string" && contract.meta.artifact_title
          ? contract.meta.artifact_title
          : `artifact-${vars.id.slice(0, 8)}`;
      const filename = rawTitle.replace(/[\\/]/g, "_");
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(t("share.artifactDownloaded"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.artifactDownloadFailed", { msg: error.message }), "error"),
  });

  const readProject = useMutation({
    mutationFn: (vars: { id: string; token: string }) =>
      shareAPI.projectAccess(vars.id, vars.token),
    onSuccess: (data) => setSharedProject(data),
    onError: (error: Error) =>
      toast(t("share.projectReadFailed", { msg: error.message }), "error"),
  });

  const readAgentTask = useMutation({
    mutationFn: (vars: { id: string; token: string }) =>
      shareAPI.agentTaskAccess(vars.id, vars.token),
    onSuccess: (data) => setSharedTask(data),
    onError: (error: Error) =>
      toast(t("share.agentTaskReadFailed", { msg: error.message }), "error"),
  });

  const readMemory = useMutation({
    mutationFn: (vars: { id: string; token: string }) =>
      shareAPI.memoryAccess(vars.id, vars.token),
    onSuccess: (data) => setSharedMemory(data),
    onError: (error: Error) =>
      toast(t("share.memoryReadFailed", { msg: error.message }), "error"),
  });

  const submitProjectProposal = useMutation({
    mutationFn: (vars: {
      id: string;
      token: string;
      kind: ShareProposalKind;
      text: string;
    }) =>
      shareAPI.submitProjectProposal(vars.id, vars.token, {
        kind: vars.kind,
        text: vars.text,
      }),
    onSuccess: (data, vars) => {
      setProposalText("");
      setLastProposal(data);
      queryClient.invalidateQueries({
        queryKey: ["share", "proposals", vars.id],
      });
      toast(t("share.proposalSubmitted"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.proposalSubmitFailed", { msg: error.message }), "error"),
  });

  const submitTaskInput = useMutation({
    mutationFn: (vars: {
      id: string;
      token: string;
      text: string;
      request_id?: string;
    }) =>
      shareAPI.submitTaskInput(vars.id, vars.token, {
        text: vars.text,
        ...(vars.request_id ? { request_id: vars.request_id } : {}),
      }),
    onSuccess: (data) => {
      setTaskInputText("");
      setTaskInputRequestId("");
      setLastTaskInput(data);
      toast(t("share.taskInputSubmitted"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.taskInputFailed", { msg: error.message }), "error"),
  });

  const capability = useMutation({
    mutationFn: (id: string) => shareAPI.issueCapability(id),
    onSuccess: (data) => {
      setIssuedCapability(data);
      setSharedProject(null);
      setSharedTask(null);
      setSharedMemory(null);
      setLastProposal(null);
      setLastTaskInput(null);
      toast(
        t("share.capabilityIssued", {
          scopes: data.scopes.join(", "),
          time: formatTime(data.expires_at),
        }),
        "success",
      );
    },
    onError: (error: Error) =>
      toast(t("share.actionFailed", { msg: error.message }), "error"),
  });

  const loading =
    (ownedQ.isLoading && !ownedQ.data) ||
    (receivedQ.isLoading && !receivedQ.data);
  const loadError = ownedQ.error ?? receivedQ.error;
  if (loading) return <Loading label={t("share.loading")} />;
  if (loadError && !ownedQ.data && !receivedQ.data) {
    return (
      <ErrorState
        error={loadError}
        onRetry={() => {
          ownedQ.refetch();
          receivedQ.refetch();
        }}
        title={t("share.loadFailed", {
          msg: loadError instanceof Error ? loadError.message : "",
        })}
      />
    );
  }

  const databasesList = databases.data ?? [];
  const dbName = (id: string) => {
    const found = databasesList.find((item) => String(item.id) === id);
    return found ? found.name : `#${id}`;
  };
  const owned = ownedQ.data ?? [];
  const received = receivedQ.data ?? [];
  const issuedContract = issuedCapability
    ? [...owned, ...received].find(
        (contract) => contract.id === issuedCapability.contract_id,
      )
    : undefined;

  const renderContract = (contract: ShareContract, side: "owned" | "received") => {
    const isE2ee = contract.mode === "e2ee_space";
    const isArtifact = contract.resource_type === "artifact";
    const isProject = contract.resource_type === "project";
    const isTask = contract.resource_type === "agent_task";
    const isMemory = contract.resource_type === "memory";
    const artifactTitle =
      typeof contract.meta?.artifact_title === "string" && contract.meta.artifact_title
        ? contract.meta.artifact_title
        : `#${contract.resource_id.slice(0, 8)}`;
    const projectName =
      typeof contract.meta?.project_name === "string" && contract.meta.project_name
        ? contract.meta.project_name
        : `#${contract.resource_id.slice(0, 8)}`;
    const taskTitle =
      typeof contract.meta?.task_title === "string" && contract.meta.task_title
        ? contract.meta.task_title
        : `#${contract.resource_id.slice(0, 8)}`;
    const taskStage =
      typeof contract.meta?.task_stage === "string" && contract.meta.task_stage
        ? contract.meta.task_stage
        : "—";
    const resourceName = isArtifact
      ? artifactTitle
      : isProject
        ? projectName
        : isTask
          ? `${taskTitle} · ${taskStage}`
          : isMemory
            ? t("share.memoryResourceName")
            : dbName(contract.resource_id);
    const otherTenant = side === "owned"
      ? contract.grantee_tenant_id
      : contract.owner_tenant_id;
    return (
      <li key={contract.id} className="space-y-2 py-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <StatusBadge tone={statusTone(contract.status)}>
            {t(STATUS_KEY[contract.status])}
          </StatusBadge>
          <StatusBadge tone={isE2ee ? "warning" : "neutral"}>
            {modeLabel(contract.mode, t)}
          </StatusBadge>
          <span className="text-[--text-sm] font-medium text-ink">
            {t(
              isArtifact
                ? side === "owned"
                  ? "share.ownedArtifactMeta"
                  : "share.receivedArtifactMeta"
                : isProject
                  ? side === "owned"
                    ? "share.ownedProjectMeta"
                    : "share.receivedProjectMeta"
                  : isTask
                    ? side === "owned"
                      ? "share.ownedTaskMeta"
                      : "share.receivedTaskMeta"
                    : isMemory
                      ? side === "owned"
                        ? "share.ownedMemoryMeta"
                        : "share.receivedMemoryMeta"
                      : side === "owned"
                        ? "share.ownedMeta"
                        : "share.receivedMeta",
              {
                resource: resourceName,
                tenant: otherTenant,
              },
            )}
          </span>
          <span className="ml-auto font-mono text-[10px] text-ink-subtle">
            {contract.id.slice(0, 8)}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-ink-subtle">
          <span>{t("share.scopes", { scopes: contract.scopes.join(", ") })}</span>
          <span>·</span>
          <span>{t("share.keyVersion", { version: contract.key_version })}</span>
          <span>·</span>
          <span>{t("share.createdAt", { time: formatTime(contract.created_at) })}</span>
          {isE2ee && (
            <>
              <span>·</span>
              <span>
                {t("share.ciphertextMeta", {
                  version: contract.ciphertext.version,
                  bytes: contract.ciphertext.bytes,
                })}
              </span>
            </>
          )}
        </div>
        <p className="flex items-start gap-1.5 text-[11px] leading-relaxed text-ink-muted">
          <InfoIcon className="mt-0.5 h-3 w-3 shrink-0 text-ink-subtle" aria-hidden />
          <span>{contract.notice}</span>
        </p>
        {contract.degraded_reasons &&
          Object.keys(contract.degraded_reasons).length > 0 && (
            <p className="flex items-start gap-1.5 text-[11px] leading-relaxed text-warning">
              <WarningIcon className="mt-0.5 h-3 w-3 shrink-0" aria-hidden />
              <span>
                {t("share.degradedPrefix")}{" "}
                {Object.values(contract.degraded_reasons).join("；")}
              </span>
            </p>
          )}
        <p className="flex items-start gap-1.5 text-[11px] leading-relaxed text-warning">
          <WarningIcon className="mt-0.5 h-3 w-3 shrink-0" aria-hidden />
          <span>{contract.recall_notice}</span>
        </p>
        {side === "received" && isE2ee && contract.status === "active" && (
          <div className="space-y-1.5 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2">
            <p className="text-[10px] leading-relaxed text-ink-subtle">
              {t("share.e2eeDecryptHint")}
            </p>
            <div className="flex flex-wrap items-end gap-1.5">
              <TextInput
                type="password"
                label={t("share.e2eeDecryptPassphraseLabel")}
                placeholder={t("share.e2eeDecryptPassphrasePlaceholder")}
                value={decryptPassphrase}
                onChange={(e) => setDecryptPassphrase(e.target.value)}
                className="min-w-[180px] flex-1"
              />
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={decryptE2ee.isPending || !decryptPassphrase.trim()}
                onClick={() =>
                  decryptE2ee.mutate({
                    contractId: contract.id,
                    passphrase: decryptPassphrase,
                  })
                }
              >
                {decryptE2ee.isPending
                  ? t("share.e2eeDecrypting")
                  : t("share.e2eeDecryptButton")}
              </button>
            </div>
            {decryptError?.contractId === contract.id && (
              <p className="text-[10px] text-danger">{decryptError.message}</p>
            )}
            {decryptedPlaintext[contract.id] !== undefined && (
              <div className="space-y-1">
                <p className="text-[10px] font-medium text-ink-muted">
                  {t("share.e2eeDecryptedTitle")}
                </p>
                <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-[--radius-sm] border border-line-subtle bg-surface px-2 py-1.5 text-[11px] leading-relaxed text-ink">
                  {decryptedPlaintext[contract.id]}
                </pre>
              </div>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-1.5">
          {side === "received" && contract.status === "pending" && canManage && (
            <>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={accept.isPending}
                onClick={() => accept.mutate(contract.id)}
              >
                {t("share.accept")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                disabled={reject.isPending}
                onClick={() => reject.mutate(contract.id)}
              >
                {t("share.reject")}
              </button>
            </>
          )}
          {side === "received" && contract.status === "active" && (
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              disabled={capability.isPending}
              onClick={() => capability.mutate(contract.id)}
            >
              {t("share.issueCapability")}
            </button>
          )}
          {side === "owned" && canManage && ["pending", "active"].includes(contract.status) && (
            <>
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                disabled={rotate.isPending}
                onClick={() => {
                  if (isE2ee) {
                    setRotatingId(
                      rotatingId === contract.id ? null : contract.id,
                    );
                    setRotateWrappedKey("");
                  } else {
                    rotate.mutate({ id: contract.id });
                  }
                }}
              >
                {t("share.rotateKey")}
              </button>
              {isE2ee && (
                <button
                  type="button"
                  className="a-btn a-btn-outline !py-1 text-[11px]"
                  onClick={() => {
                    setUploadingId(
                      uploadingId === contract.id ? null : contract.id,
                    );
                    setCiphertext("");
                  }}
                >
                  {t("share.uploadCiphertext")}
                </button>
              )}
            </>
          )}
          {(contract.status === "pending" || contract.status === "active") && canManage && (
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              disabled={revoke.isPending}
              onClick={() => revoke.mutate(contract.id)}
            >
              {t("share.revoke")}
            </button>
          )}
        </div>

        {!isE2ee && (isProject || isTask) && contract.status === "active" && (
          <ShareContractNotes
            contract={contract}
            canManage={canManage}
            isOwnerSide={
              activeTenant != null && contract.owner_tenant_id === activeTenant
            }
          />
        )}
        {!isE2ee && (isProject || isTask) && contract.status === "active" && (
          <ShareContractDisputes
            contract={contract}
            canManage={canManage}
            isOwnerSide={
              activeTenant != null && contract.owner_tenant_id === activeTenant
            }
          />
        )}
        {!isE2ee && isProject && contract.status === "active" && (
          <ShareContractProposals
            contract={contract}
            canManage={canManage}
            isOwnerSide={
              activeTenant != null && contract.owner_tenant_id === activeTenant
            }
          />
        )}

        {rotatingId === contract.id && isE2ee && (
          <div className="space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
            <TextArea
              label={t("share.rotateWrappedLabel")}
              placeholder={t("share.rotateWrappedPlaceholder")}
              value={rotateWrappedKey}
              onChange={(e) => setRotateWrappedKey(e.target.value)}
              rows={2}
            />
            <div className="flex justify-end gap-1.5">
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                onClick={() => setRotatingId(null)}
              >
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={rotate.isPending || !rotateWrappedKey.trim()}
                onClick={() =>
                  rotate.mutate({
                    id: contract.id,
                    wrapped: rotateWrappedKey.trim(),
                  })
                }
              >
                {t("share.confirmRotate")}
              </button>
            </div>
          </div>
        )}
        {uploadingId === contract.id && isE2ee && (
          <div className="space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
            <TextArea
              label={t("share.ciphertextLabel")}
              placeholder={t("share.ciphertextPlaceholder")}
              value={ciphertext}
              onChange={(e) => setCiphertext(e.target.value)}
              rows={3}
            />
            <div className="flex justify-end gap-1.5">
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                onClick={() => setUploadingId(null)}
              >
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={upload.isPending || !ciphertext.trim()}
                onClick={() =>
                  upload.mutate({ id: contract.id, ciphertext: ciphertext.trim() })
                }
              >
                {t("share.confirmUpload")}
              </button>
            </div>
          </div>
        )}
      </li>
    );
  };

  return (
    <div className="space-y-4">
      <Panel
        title={t("share.boundaryTitle")}
        description={t("share.desc")}
        bodyClass="space-y-2 px-4 py-3"
      >
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-ink-muted">
          <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-subtle" aria-hidden />
          <span>{t("share.boundaryTrusted")}</span>
        </p>
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-ink-muted">
          <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-subtle" aria-hidden />
          <span>{t("share.boundaryE2ee")}</span>
        </p>
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-warning">
          <WarningIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          <span>{t("share.boundaryRecall")}</span>
        </p>
      </Panel>

      <Panel
        title={t("share.createTitle")}
        description={t("share.createDesc")}
        bodyClass="space-y-3 px-4 py-3"
      >
        <div className="grid gap-3 sm:grid-cols-2">
          <Select
            label={t("share.resourceTypeLabel")}
            value={resourceType}
            onChange={(value) => {
              const raw = String(value);
              const next: ShareResourceType =
                raw === "artifact"
                  ? "artifact"
                  : raw === "project"
                    ? "project"
                    : raw === "agent_task"
                      ? "agent_task"
                      : raw === "memory"
                        ? "memory"
                        : "database";
              setResourceType(next);
              if (next === "artifact" || next === "memory") {
                setMode("trusted_local_node");
                setScopeMode("read");
              } else if (next === "project" || next === "agent_task") {
                setMode("trusted_local_node");
              }
            }}
            options={[
              { value: "database", label: t("share.resourceTypeDatabase") },
              { value: "artifact", label: t("share.resourceTypeArtifact") },
              { value: "project", label: t("share.resourceTypeProject") },
              { value: "agent_task", label: t("share.resourceTypeAgentTask") },
              { value: "memory", label: t("share.resourceTypeMemory") },
            ]}
          />
          {resourceType === "artifact" ? (
            <TextInput
              label={t("share.artifactLabel")}
              placeholder={t("share.artifactPlaceholder")}
              value={artifactId}
              onChange={(e) => setArtifactId(e.target.value)}
            />
          ) : resourceType === "project" ? (
            <TextInput
              label={t("share.projectLabel")}
              placeholder={t("share.projectPlaceholder")}
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
            />
          ) : resourceType === "agent_task" ? (
            <TextInput
              label={t("share.taskLabel")}
              placeholder={t("share.taskPlaceholder")}
              value={taskId}
              onChange={(e) => setTaskId(e.target.value)}
            />
          ) : resourceType === "memory" ? (
            <TextInput
              label={t("share.memoryLabel")}
              value={t("share.memoryScopeValue")}
              onChange={() => {}}
              disabled
            />
          ) : (
            <Select
              label={t("share.resourceLabel")}
              value={resourceId}
              onChange={(value) => setResourceId(String(value))}
              placeholder={
                databasesList.length
                  ? t("share.resourcePlaceholder")
                  : t("share.noDatabases")
              }
              disabled={!canManage || databasesList.length === 0}
              options={databasesList.map((db) => ({
                value: String(db.id),
                label: `${db.name} (#${db.id})`,
              }))}
            />
          )}
          <TextInput
            label={t("share.granteeLabel")}
            placeholder={t("share.granteePlaceholder")}
            inputMode="numeric"
            value={granteeTenant}
            onChange={(e) => setGranteeTenant(e.target.value.replace(/\D/g, ""))}
          />
          <Select
            label={t("share.modeLabel")}
            value={
              resourceType === "artifact" ||
              resourceType === "project" ||
              resourceType === "agent_task" ||
              resourceType === "memory"
                ? "trusted_local_node"
                : mode
            }
            onChange={(value) => {
              const next = String(value) as ShareMode;
              setMode(next);
              if (next === "e2ee_space") setScopeMode("read");
            }}
            disabled={
              resourceType === "artifact" ||
              resourceType === "project" ||
              resourceType === "agent_task" ||
              resourceType === "memory"
            }
            options={[
              { value: "trusted_local_node", label: t("share.modeTrusted") },
              { value: "e2ee_space", label: t("share.modeE2ee") },
            ]}
          />
          <Select
            label={t("share.scopesLabel")}
            value={
              resourceType === "artifact" || resourceType === "memory"
                ? "read"
                : scopeMode
            }
            onChange={(value) =>
              setScopeMode(String(value) as "read" | "read_write")
            }
            disabled={
              mode === "e2ee_space" ||
              resourceType === "artifact" ||
              resourceType === "memory"
            }
            options={[
              { value: "read", label: t("share.scopeRead") },
              { value: "read_write", label: t("share.scopeReadWrite") },
            ]}
          />
        </div>
        {resourceType === "artifact" && (
          <p className="text-[11px] text-ink-subtle">{t("share.artifactModeHint")}</p>
        )}
        {resourceType === "project" && (
          <p className="text-[11px] text-ink-subtle">{t("share.projectModeHint")}</p>
        )}
        {resourceType === "agent_task" && (
          <p className="text-[11px] text-ink-subtle">{t("share.taskModeHint")}</p>
        )}
        {resourceType === "memory" && (
          <>
            <p className="text-[11px] text-ink-subtle">{t("share.memoryModeHint")}</p>
            <div className="space-y-1.5 rounded-[--radius-md] border border-line-subtle bg-surface-sunken/50 p-2.5">
              <p className="text-[11px] text-ink-subtle">{t("share.memorySelectHint")}</p>
              {memoryCandidatesQ.isLoading ? (
                <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
              ) : memoryCandidatesQ.isError ? (
                <ErrorState
                  error={memoryCandidatesQ.error}
                  onRetry={() => void memoryCandidatesQ.refetch()}
                />
              ) : eligibleMemories.length === 0 ? (
                <p className="text-[11px] text-ink-subtle">{t("share.memorySelectEmpty")}</p>
              ) : (
                <ul className="max-h-40 space-y-1 overflow-y-auto overscroll-contain">
                  {eligibleMemories.map((item) => (
                    <li key={item.id}>
                      <label className="flex cursor-pointer items-start gap-2 rounded-[--radius-sm] px-1 py-1 text-[11px] hover:bg-surface-hover">
                        <input
                          type="checkbox"
                          className="mt-0.5"
                          checked={memoryIds.includes(item.id)}
                          onChange={(event) =>
                            setMemoryIds((prev) =>
                              event.target.checked
                                ? [...prev, item.id]
                                : prev.filter((id) => id !== item.id),
                            )
                          }
                        />
                        <span className="min-w-0 flex-1">
                          <span className="block text-[10px] text-ink-subtle">
                            {item.memory_type}
                          </span>
                          <span className="block truncate text-ink" title={item.text}>
                            {item.text}
                          </span>
                        </span>
                      </label>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </>
        )}
        {resourceType === "database" && mode === "e2ee_space" && (
          <>
            <div className="space-y-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken/50 p-2.5">
              <p className="text-[10px] leading-relaxed text-ink-subtle">
                {t("share.e2eeEncryptHint")}
              </p>
              <div className="grid gap-2 sm:grid-cols-2">
                <TextInput
                  type="password"
                  label={t("share.e2eePassphraseLabel")}
                  placeholder={t("share.e2eePassphrasePlaceholder")}
                  value={e2eePassphrase}
                  onChange={(e) => setE2eePassphrase(e.target.value)}
                />
                <TextArea
                  label={t("share.e2eePlaintextLabel")}
                  placeholder={t("share.e2eePlaintextPlaceholder")}
                  value={e2eePlaintext}
                  onChange={(e) => setE2eePlaintext(e.target.value)}
                  rows={2}
                />
              </div>
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                disabled={encrypting || !e2eePassphrase.trim() || !e2eePlaintext.trim()}
                onClick={() => void prepareE2eePayload()}
              >
                {encrypting ? t("share.e2eeEncrypting") : t("share.e2eeEncryptButton")}
              </button>
              {e2eeError && <p className="text-[10px] text-danger">{e2eeError}</p>}
            </div>
            <TextArea
              label={t("share.wrappedKeyLabel")}
              placeholder={t("share.wrappedKeyPlaceholder")}
              value={wrappedKey}
              onChange={(e) => setWrappedKey(e.target.value)}
              rows={2}
            />
          </>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2">
          {!canManage ? (
            <p className="text-[11px] text-ink-subtle">{t("share.managerOnly")}</p>
          ) : (
            <p className="text-[11px] leading-relaxed text-ink-subtle">
              {t("share.createHint")}
            </p>
          )}
          <button
            type="button"
            className="a-btn a-btn-primary !py-1.5 text-[12px]"
            disabled={
              create.isPending ||
              !canManage ||
              (resourceType === "artifact"
                ? !artifactId.trim()
                : resourceType === "project"
                  ? !projectId.trim()
                  : resourceType === "agent_task"
                    ? !taskId.trim()
                    : resourceType === "memory"
                      ? activeTenant == null
                      : !resourceId) ||
              !granteeTenant ||
              (resourceType === "database" &&
                mode === "e2ee_space" &&
                !wrappedKey.trim())
            }
            onClick={() => create.mutate()}
          >
            {create.isPending ? t("share.creating") : t("share.create")}
          </button>
        </div>
      </Panel>

      {issuedCapability && (
        <Panel
          title={t("share.issuedTitle")}
          description={t("share.issuedDesc")}
          bodyClass="space-y-2 px-4 py-3"
        >
          <TextArea
            readOnly
            rows={3}
            aria-label={t("share.capabilityLabel")}
            value={issuedCapability.token}
            className="font-mono !text-[10px] break-all"
          />
          <p className="text-[11px] text-ink-subtle tnum">
            {t("share.capabilityMeta", {
              id: issuedCapability.contract_id.slice(0, 8),
              version: issuedCapability.key_version,
              scopes: issuedCapability.scopes.join(", "),
              time: formatTime(issuedCapability.expires_at),
            })}
          </p>
          <p className="text-[11px] leading-relaxed text-ink-muted">
            {issuedCapability.notice}
          </p>
          {[...(ownedQ.data ?? []), ...(receivedQ.data ?? [])].find(
            (contract) => contract.id === issuedCapability.contract_id,
          )?.resource_type === "artifact" && (
            <div>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={downloadArtifact.isPending}
                onClick={() =>
                  downloadArtifact.mutate({
                    id: issuedCapability.contract_id,
                    token: issuedCapability.token,
                  })
                }
              >
                {downloadArtifact.isPending
                  ? t("share.downloadingArtifact")
                  : t("share.downloadArtifact")}
              </button>
            </div>
          )}
          {[...(ownedQ.data ?? []), ...(receivedQ.data ?? [])].find(
            (contract) => contract.id === issuedCapability.contract_id,
          )?.resource_type === "project" &&
            issuedCapability.mode !== "e2ee_space" && (
            <div>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={readProject.isPending}
                onClick={() =>
                  readProject.mutate({
                    id: issuedCapability.contract_id,
                    token: issuedCapability.token,
                  })
                }
              >
                {readProject.isPending
                  ? t("share.readingProject")
                  : t("share.readProject")}
              </button>
            </div>
          )}
          {[...(ownedQ.data ?? []), ...(receivedQ.data ?? [])].find(
            (contract) => contract.id === issuedCapability.contract_id,
          )?.resource_type === "agent_task" && (
            <div>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={readAgentTask.isPending}
                onClick={() =>
                  readAgentTask.mutate({
                    id: issuedCapability.contract_id,
                    token: issuedCapability.token,
                  })
                }
              >
                {readAgentTask.isPending
                  ? t("share.readingAgentTask")
                  : t("share.readAgentTask")}
              </button>
            </div>
          )}
          {[...(ownedQ.data ?? []), ...(receivedQ.data ?? [])].find(
            (contract) => contract.id === issuedCapability.contract_id,
          )?.resource_type === "memory" && (
            <div>
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={readMemory.isPending}
                onClick={() =>
                  readMemory.mutate({
                    id: issuedCapability.contract_id,
                    token: issuedCapability.token,
                  })
                }
              >
                {readMemory.isPending
                  ? t("share.readingMemory")
                  : t("share.readMemory")}
              </button>
            </div>
          )}
          {sharedTask && (
            <div className="space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
              <p className="text-[11px] font-medium text-ink">
                {t("share.sharedTaskMeta", {
                  title: sharedTask.task.title,
                  stage: sharedTask.task.stage,
                })}
              </p>
              {sharedTask.latest_report ? (
                <TextArea
                  readOnly
                  rows={4}
                  aria-label={t("share.sharedTaskReportLabel")}
                  value={sharedTask.latest_report.summary}
                  className="font-mono !text-[10px]"
                />
              ) : (
                <p className="text-[11px] text-ink-subtle">
                  {t("share.sharedTaskNoReport")}
                </p>
              )}
              {sharedTask.latest_report?.next_action && (
                <p className="text-[11px] leading-relaxed text-ink-muted">
                  {t("share.sharedTaskNextAction", {
                    action: sharedTask.latest_report.next_action,
                  })}
                </p>
              )}
              <p className="text-[11px] text-ink-subtle">
                {t("share.sharedTaskCounts", {
                  evidence: sharedTask.evidence.length,
                  attention: sharedTask.attention.length,
                })}
              </p>
            </div>
          )}
          {sharedMemory && (
            <div className="space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
              <p className="text-[11px] font-medium text-ink">
                {t("share.sharedMemoryMeta", {
                  count: sharedMemory.memory.count,
                  scope:
                    sharedMemory.memory.scope === "selected"
                      ? t("share.memoryScopeSelected")
                      : t("share.memoryScopeAll"),
                })}
              </p>
              {sharedMemory.memory.items.length === 0 ? (
                <p className="text-[11px] text-ink-subtle">
                  {t("share.sharedMemoryEmpty")}
                </p>
              ) : (
                <ul className="max-h-56 space-y-1.5 overflow-y-auto overscroll-contain">
                  {sharedMemory.memory.items.map((item) => (
                    <li key={item.id} className="text-[11px] leading-relaxed text-ink">
                      <span className="mr-1 rounded-full border border-line-subtle px-1.5 text-[10px] text-ink-subtle">
                        {item.memory_type}
                      </span>
                      {item.text}
                    </li>
                  ))}
                </ul>
              )}
              {sharedMemory.memory.truncated && (
                <p className="text-[10px] text-ink-subtle">
                  {t("share.sharedMemoryTruncated")}
                </p>
              )}
            </div>
          )}
          {sharedProject && (
            <div className="space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
              <p className="text-[11px] font-medium text-ink">
                {t("share.sharedProjectMeta", {
                  name: sharedProject.project.name,
                  slug: sharedProject.project.slug || "—",
                  revision: sharedProject.project.revision,
                })}
              </p>
              <TextArea
                readOnly
                rows={5}
                aria-label={t("share.sharedProjectBriefLabel")}
                value={sharedProject.brief.text}
                className="font-mono !text-[10px]"
              />
              <p className="text-[11px] text-ink-subtle">
                {t("share.sharedProjectCounts", {
                  decisions: sharedProject.state.decisions.length,
                  constraints: sharedProject.state.constraints.length,
                  open_loops: sharedProject.state.open_loops.length,
                  next_steps: sharedProject.state.next_steps.length,
                  notes: sharedProject.state.notes.length,
                  changes: sharedProject.state.recent_changes.length,
                })}
                {sharedProject.brief.truncated
                  ? ` ${t("share.sharedProjectTruncated")}`
                  : ""}
              </p>
              {sharedProject.state.focus && (
                <p className="text-[11px] leading-relaxed text-ink-muted">
                  {t("share.sharedProjectFocus", {
                    focus: sharedProject.state.focus,
                  })}
                </p>
              )}
            </div>
          )}
          {issuedContract?.resource_type === "project" &&
            issuedCapability.scopes.includes("share:write") && (
              <div className="space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
                <p className="text-[11px] font-medium text-ink">
                  {t("share.submitProjectProposalTitle")}
                </p>
                <Select
                  label={t("share.proposalKindLabel")}
                  value={proposalKind}
                  onChange={(value) =>
                    setProposalKind(String(value) as ShareProposalKind)
                  }
                  options={[
                    { value: "decision", label: t("share.proposalKindDecision") },
                    { value: "constraint", label: t("share.proposalKindConstraint") },
                    { value: "open_loop", label: t("share.proposalKindOpenLoop") },
                    { value: "next_step", label: t("share.proposalKindNextStep") },
                    { value: "note", label: t("share.proposalKindNote") },
                  ]}
                />
                <TextArea
                  label={t("share.proposalTextLabel")}
                  placeholder={t("share.proposalTextPlaceholder")}
                  value={proposalText}
                  onChange={(e) => setProposalText(e.target.value)}
                  rows={2}
                />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-[10px] text-ink-subtle">
                    {lastProposal
                      ? t("share.proposalSubmittedDetail", {
                          id: lastProposal.id.slice(0, 8),
                        })
                      : ""}
                  </p>
                  <button
                    type="button"
                    className="a-btn a-btn-primary !py-1 text-[11px]"
                    disabled={submitProjectProposal.isPending || !proposalText.trim()}
                    onClick={() =>
                      submitProjectProposal.mutate({
                        id: issuedCapability.contract_id,
                        token: issuedCapability.token,
                        kind: proposalKind,
                        text: proposalText.trim(),
                      })
                    }
                  >
                    {submitProjectProposal.isPending
                      ? t("share.submittingProposal")
                      : t("share.submitProposal")}
                  </button>
                </div>
              </div>
            )}
          {issuedContract?.resource_type === "agent_task" &&
            issuedCapability.scopes.includes("share:write") && (
              <div className="space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
                <p className="text-[11px] font-medium text-ink">
                  {t("share.taskInputTitle")}
                </p>
                <TextArea
                  label={t("share.taskInputLabel")}
                  placeholder={t("share.taskInputPlaceholder")}
                  value={taskInputText}
                  onChange={(e) => setTaskInputText(e.target.value)}
                  rows={2}
                />
                <TextInput
                  label={t("share.taskInputRequestIdLabel")}
                  placeholder={t("share.taskInputRequestIdPlaceholder")}
                  value={taskInputRequestId}
                  onChange={(e) => setTaskInputRequestId(e.target.value)}
                />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-[10px] text-ink-subtle">
                    {lastTaskInput
                      ? t("share.taskInputSubmittedDetail", {
                          id: lastTaskInput.id.slice(0, 8),
                        })
                      : ""}
                  </p>
                  <button
                    type="button"
                    className="a-btn a-btn-primary !py-1 text-[11px]"
                    disabled={submitTaskInput.isPending || !taskInputText.trim()}
                    onClick={() =>
                      submitTaskInput.mutate({
                        id: issuedCapability.contract_id,
                        token: issuedCapability.token,
                        text: taskInputText.trim(),
                        request_id: taskInputRequestId.trim() || undefined,
                      })
                    }
                  >
                    {submitTaskInput.isPending
                      ? t("share.taskInputSubmitting")
                      : t("share.taskInputSubmit")}
                  </button>
                </div>
              </div>
            )}
          {issuedCapability.degraded.length > 0 && (
            <p className="text-[11px] leading-relaxed text-warning">
              {t("share.degradedPrefix")}{" "}
              {Object.values(issuedCapability.capabilities.degraded_reasons).join("；")}
            </p>
          )}
          <p className="text-[11px] leading-relaxed text-warning">
            {issuedCapability.recall_notice}
          </p>
        </Panel>
      )}

      <Panel
        title={t("share.ownedTitle")}
        description={t("share.ownedDesc")}
        bodyClass="px-4 py-3"
      >
        {owned.length === 0 ? (
          <EmptyState
            icon={KeyIcon}
            title={t("share.emptyOwned")}
            description={t("share.emptyOwnedDesc")}
          />
        ) : (
          <ul className="divide-y divide-line-subtle">
            {owned.map((contract) => renderContract(contract, "owned"))}
          </ul>
        )}
      </Panel>

      <Panel
        title={t("share.receivedTitle")}
        description={t("share.receivedDesc")}
        bodyClass="px-4 py-3"
      >
        {received.length === 0 ? (
          <EmptyState
            icon={KeyIcon}
            title={t("share.emptyReceived")}
            description={t("share.emptyReceivedDesc")}
          />
        ) : (
          <ul className="divide-y divide-line-subtle">
            {received.map((contract) => renderContract(contract, "received"))}
          </ul>
        )}
      </Panel>
    </div>
  );
}
