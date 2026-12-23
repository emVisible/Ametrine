// src/components/DeviceCapabilityPanel.tsx
// 统一设备身份（注册/公钥轮换/吊销）与 cap_ 能力令牌（签发/吊销/委托说明）。
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  capabilityAPI,
  deviceAPI,
  type CapabilityIssued,
  type DeviceKind,
  type DeviceTrust,
} from "../api/device";
import { useConfirm } from "../hooks/useConfirm";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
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
  Toggle,
} from "./ui";
import { InfoIcon, KeyIcon, WarningIcon } from "./icons";

const KIND_KEY: Record<DeviceKind, MsgKey> = {
  desktop: "device.kindDesktop",
  mobile: "device.kindMobile",
  runtime: "device.kindRuntime",
  agent: "device.kindAgent",
};
const TRUST_KEY: Record<DeviceTrust, MsgKey> = {
  trusted: "device.trustTrusted",
  standard: "device.trustStandard",
  limited: "device.trustLimited",
};

function formatTime(raw?: string | null) {
  if (!raw) return "—";
  return raw.replace("T", " ").slice(0, 16);
}

export function DeviceCapabilityPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const [includeRevoked, setIncludeRevoked] = useState(false);

  const [name, setName] = useState("");
  const [kind, setKind] = useState<DeviceKind>("desktop");
  const [trust, setTrust] = useState<DeviceTrust>("trusted");
  const [publicKey, setPublicKey] = useState("");
  const [rotatingId, setRotatingId] = useState<string | null>(null);
  const [rotatePublicKey, setRotatePublicKey] = useState("");

  const [audience, setAudience] = useState("generic");
  const [scopesText, setScopesText] = useState("read");
  const [ttlSeconds, setTtlSeconds] = useState(3600);
  const [deviceId, setDeviceId] = useState("");
  const [issued, setIssued] = useState<CapabilityIssued | null>(null);

  const devicesQ = useQuery({
    queryKey: ["devices", includeRevoked],
    queryFn: () => deviceAPI.list(includeRevoked),
    staleTime: 10_000,
  });
  const capsQ = useQuery({
    queryKey: ["capabilities", includeRevoked],
    queryFn: () => capabilityAPI.list(includeRevoked),
    staleTime: 10_000,
  });

  const invalidateDevices = () =>
    queryClient.invalidateQueries({ queryKey: ["devices"] });
  const invalidateCaps = () =>
    queryClient.invalidateQueries({ queryKey: ["capabilities"] });

  const register = useMutation({
    mutationFn: () =>
      deviceAPI.register({
        name: name.trim(),
        kind,
        trust_level: trust,
        public_key: publicKey.trim() || null,
      }),
    onSuccess: () => {
      setName("");
      setPublicKey("");
      invalidateDevices();
      toast(t("device.registered"), "success");
    },
    onError: (error: Error) =>
      toast(t("device.actionFailed", { msg: error.message }), "error"),
  });

  const rotate = useMutation({
    mutationFn: (vars: { id: string; publicKey: string }) =>
      deviceAPI.rotateKey(vars.id, vars.publicKey),
    onSuccess: () => {
      setRotatingId(null);
      setRotatePublicKey("");
      invalidateDevices();
      invalidateCaps();
      toast(t("device.rotated"), "success");
    },
    onError: (error: Error) =>
      toast(t("device.actionFailed", { msg: error.message }), "error"),
  });

  const revokeDevice = useMutation({
    mutationFn: (id: string) => deviceAPI.revoke(id),
    onSuccess: () => {
      invalidateDevices();
      invalidateCaps();
      toast(t("device.revoked"), "success");
    },
    onError: (error: Error) =>
      toast(t("device.actionFailed", { msg: error.message }), "error"),
  });

  const issue = useMutation({
    mutationFn: () =>
      capabilityAPI.issue({
        audience: audience.trim() || "generic",
        scopes: scopesText
          .split(/[,，\s]+/)
          .map((item) => item.trim())
          .filter(Boolean),
        ttl_seconds: ttlSeconds,
        device_id: deviceId || null,
      }),
    onSuccess: (data) => {
      setIssued(data);
      invalidateCaps();
      toast(t("device.capabilityIssued"), "success");
    },
    onError: (error: Error) =>
      toast(t("device.actionFailed", { msg: error.message }), "error"),
  });

  const revokeCap = useMutation({
    mutationFn: (jti: string) => capabilityAPI.revoke(jti),
    onSuccess: () => {
      invalidateCaps();
      toast(t("device.capabilityRevoked"), "success");
    },
    onError: (error: Error) =>
      toast(t("device.actionFailed", { msg: error.message }), "error"),
  });

  if (devicesQ.isLoading || capsQ.isLoading) {
    return <Loading label={t("device.loading")} />;
  }
  if (devicesQ.isError || capsQ.isError) {
    const error = devicesQ.error ?? capsQ.error;
    return (
      <ErrorState
        error={error}
        onRetry={() => {
          devicesQ.refetch();
          capsQ.refetch();
        }}
        title={t("device.loadFailed", {
          msg: error instanceof Error ? error.message : "",
        })}
      />
    );
  }
  const devices = devicesQ.data ?? [];
  const activeDevices = devices.filter((item) => item.status === "active");
  const caps = capsQ.data ?? [];

  const askRevokeDevice = async (id: string, label: string) => {
    const ok = await confirm({
      title: t("device.revokeTitle", { name: label }),
      message: t("device.revokeMessage"),
      confirmLabel: t("device.revoke"),
      cancelLabel: t("common.cancel"),
      tone: "danger",
    });
    if (ok) revokeDevice.mutate(id);
  };

  return (
    <div className="space-y-4">
      <Panel
        title={t("device.boundaryTitle")}
        description={t("device.desc")}
        bodyClass="space-y-2 px-4 py-3"
      >
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-ink-muted">
          <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-subtle" aria-hidden />
          <span>{t("device.boundaryDevice")}</span>
        </p>
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-ink-muted">
          <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-subtle" aria-hidden />
          <span>{t("device.boundaryCapability")}</span>
        </p>
        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-warning">
          <WarningIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          <span>{t("device.boundaryWarning")}</span>
        </p>
        <div className="flex justify-end">
          <Toggle
            checked={includeRevoked}
            onChange={setIncludeRevoked}
            label={t("device.includeRevoked")}
          />
        </div>
      </Panel>

      <Panel
        title={t("device.registerTitle")}
        description={t("device.registerDesc")}
        bodyClass="space-y-3 px-4 py-3"
      >
        <div className="grid gap-3 sm:grid-cols-3">
          <TextInput
            label={t("device.nameLabel")}
            placeholder={t("device.namePlaceholder")}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <Select
            label={t("device.kindLabel")}
            value={kind}
            onChange={(value) => setKind(String(value) as DeviceKind)}
            options={(Object.keys(KIND_KEY) as DeviceKind[]).map((item) => ({
              value: item,
              label: t(KIND_KEY[item]),
            }))}
          />
          <Select
            label={t("device.trustLabel")}
            value={trust}
            onChange={(value) => setTrust(String(value) as DeviceTrust)}
            options={(Object.keys(TRUST_KEY) as DeviceTrust[]).map((item) => ({
              value: item,
              label: t(TRUST_KEY[item]),
            }))}
          />
        </div>
        <TextArea
          label={t("device.publicKeyLabel")}
          hint={t("device.publicKeyHint")}
          placeholder={t("device.publicKeyPlaceholder")}
          value={publicKey}
          onChange={(e) => setPublicKey(e.target.value)}
          rows={2}
          className="font-mono !text-[11px]"
        />
        <div className="flex justify-end">
          <button
            type="button"
            className="a-btn a-btn-primary !py-1.5 text-[12px]"
            disabled={register.isPending || !name.trim()}
            onClick={() => register.mutate()}
          >
            {register.isPending ? t("device.registering") : t("device.register")}
          </button>
        </div>
      </Panel>

      <Panel
        title={t("device.listTitle")}
        description={t("device.listDesc")}
        bodyClass="px-4 py-3"
      >
        {devices.length === 0 ? (
          <EmptyState
            icon={KeyIcon}
            title={t("device.empty")}
            description={t("device.emptyDesc")}
          />
        ) : (
          <ul className="divide-y divide-line-subtle">
            {devices.map((device) => (
              <li key={device.id} className="space-y-2 py-3">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[--text-sm] font-medium text-ink">
                    {device.name}
                  </span>
                  <StatusBadge tone={device.status === "active" ? "success" : "danger"}>
                    {device.status === "active"
                      ? t("device.statusActive")
                      : t("device.statusRevoked")}
                  </StatusBadge>
                  <StatusBadge>{t(KIND_KEY[device.kind])}</StatusBadge>
                  <StatusBadge>{t(TRUST_KEY[device.trust_level])}</StatusBadge>
                  <span className="ml-auto text-[11px] text-ink-subtle tnum">
                    {t("device.keyVersion", {
                      version: device.key_version,
                      key: device.has_public_key
                        ? t("device.hasPublicKey")
                        : t("device.noPublicKey"),
                    })}
                  </span>
                </div>
                <p className="text-[11px] text-ink-subtle tnum">
                  {t("device.deviceMeta", {
                    id: device.id.slice(0, 8),
                    created: formatTime(device.created_at),
                    seen: formatTime(device.last_seen_at),
                  })}
                </p>
                {device.status === "active" && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      className="a-btn a-btn-outline !py-0.5 text-[11px]"
                      onClick={() => {
                        setRotatingId(rotatingId === device.id ? null : device.id);
                        setRotatePublicKey("");
                      }}
                    >
                      {t("device.rotateKey")}
                    </button>
                    <button
                      type="button"
                      className="a-btn a-btn-outline !py-0.5 text-[11px]"
                      disabled={revokeDevice.isPending}
                      onClick={() => askRevokeDevice(device.id, device.name)}
                    >
                      {t("device.revoke")}
                    </button>
                  </div>
                )}
                {rotatingId === device.id && (
                  <div className="space-y-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
                    <TextArea
                      label={t("device.newPublicKeyLabel")}
                      placeholder={t("device.publicKeyPlaceholder")}
                      value={rotatePublicKey}
                      onChange={(e) => setRotatePublicKey(e.target.value)}
                      rows={2}
                      className="font-mono !text-[11px]"
                    />
                    <p className="text-[11px] text-warning">
                      {t("device.rotateHint")}
                    </p>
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
                        disabled={rotate.isPending || !rotatePublicKey.trim()}
                        onClick={() =>
                          rotate.mutate({
                            id: device.id,
                            publicKey: rotatePublicKey.trim(),
                          })
                        }
                      >
                        {t("device.confirmRotate")}
                      </button>
                    </div>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel
        title={t("device.capabilityTitle")}
        description={t("device.capabilityDesc")}
        bodyClass="space-y-3 px-4 py-3"
      >
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <TextInput
            label={t("device.audienceLabel")}
            value={audience}
            onChange={(e) => setAudience(e.target.value)}
            placeholder="generic"
          />
          <TextInput
            label={t("device.scopesLabel")}
            hint={t("device.scopesHint")}
            value={scopesText}
            onChange={(e) => setScopesText(e.target.value)}
            placeholder="read"
          />
          <Select
            label={t("device.ttlLabel")}
            value={String(ttlSeconds)}
            onChange={(value) => setTtlSeconds(Number(value))}
            options={[
              { value: "900", label: t("device.ttl15m") },
              { value: "3600", label: t("device.ttl1h") },
              { value: "86400", label: t("device.ttl24h") },
            ]}
          />
          <Select
            label={t("device.bindDeviceLabel")}
            value={deviceId}
            onChange={(value) => setDeviceId(String(value))}
            options={[
              { value: "", label: t("device.noDeviceBound") },
              ...activeDevices.map((item) => ({
                value: item.id,
                label: item.name,
              })),
            ]}
          />
        </div>
        <div className="flex justify-end">
          <button
            type="button"
            className="a-btn a-btn-primary !py-1.5 text-[12px]"
            disabled={
              issue.isPending ||
              !audience.trim() ||
              !scopesText.trim()
            }
            onClick={() => issue.mutate()}
          >
            {issue.isPending ? t("device.issuing") : t("device.issue")}
          </button>
        </div>
        {issued && (
          <div className="rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
            <p className="text-[11px] font-medium text-ink">
              {t("device.issuedLabel")}
            </p>
            <TextArea
              readOnly
              rows={3}
              aria-label={t("device.issuedLabel")}
              value={issued.token}
              className="mt-1 font-mono !text-[10px] break-all"
            />
            <p className="mt-1 text-[11px] text-ink-subtle tnum">
              {t("device.issuedMeta", {
                jti: issued.jti.slice(0, 8),
                audience: issued.audience,
                scopes: issued.scopes.join(", "),
                time: formatTime(issued.expires_at),
              })}
            </p>
          </div>
        )}
        {caps.length === 0 ? (
          <EmptyState
            icon={KeyIcon}
            title={t("device.capEmpty")}
            description={t("device.capEmptyDesc")}
          />
        ) : (
          <ul className="divide-y divide-line-subtle">
            {caps.map((grant) => (
              <li key={grant.jti} className="space-y-1.5 py-2.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <StatusBadge tone={grant.revoked_at ? "danger" : "success"}>
                    {grant.revoked_at
                      ? t("device.statusRevoked")
                      : t("device.statusActive")}
                  </StatusBadge>
                  <span className="text-[12px] font-medium text-ink">
                    {grant.audience}
                  </span>
                  <span className="text-[11px] text-ink-subtle">
                    {grant.scopes.join(", ")}
                  </span>
                  <span className="ml-auto font-mono text-[10px] text-ink-subtle">
                    {grant.jti.slice(0, 8)}
                  </span>
                </div>
                <p className="text-[11px] text-ink-subtle tnum">
                  {t("device.capMeta", {
                    device: grant.device_id
                      ? grant.device_id.slice(0, 8)
                      : t("device.noDeviceBound"),
                    epoch: grant.acl_epoch,
                    expires: formatTime(grant.expires_at),
                  })}
                </p>
                {grant.revoked_at ? (
                  <p className="text-[11px] text-ink-subtle">
                    {t("device.revokedReason", {
                      reason: grant.revoke_reason || "revoked",
                    })}
                  </p>
                ) : (
                  <button
                    type="button"
                    className="a-btn a-btn-outline !py-0.5 text-[11px]"
                    disabled={revokeCap.isPending}
                    onClick={() => revokeCap.mutate(grant.jti)}
                  >
                    {t("device.revokeCapability")}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </div>
  );
}
