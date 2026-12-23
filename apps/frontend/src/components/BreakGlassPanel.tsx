// src/components/BreakGlassPanel.tsx
// break-glass：平台管理员申请临时只读租户内容，由该租户 owner/admin 审批；
// 默认拒绝、限时可审计。放在系统设置页，不另开管理员专属路由，租户管理员也能进来审批。
import { useMemo, useState } from "react";
import { useCurrentUser, useIsAdmin } from "../hooks/useAuth";
import {
  useBreakGlassRequests,
  useDecideBreakGlass,
  useRequestBreakGlass,
  useTenants,
} from "../hooks/queries";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import type { BreakGlassRequest } from "../types/knowledge";
import {
  EmptyState,
  Loading,
  Panel,
  Select,
  StatusBadge,
  TextArea,
  TextInput,
} from "./ui";
import { KeyIcon } from "./icons";

const STATUS_LABEL: Record<BreakGlassRequest["status"], MsgKey> = {
  pending: "admin.breakGlass.status.pending",
  approved: "admin.breakGlass.status.approved",
  denied: "admin.breakGlass.status.denied",
};

const SCOPE_LABEL: Record<BreakGlassRequest["scope_type"], MsgKey> = {
  tenant: "admin.breakGlass.scope.tenant",
  database: "admin.breakGlass.scope.database",
  workspace: "admin.breakGlass.scope.workspace",
};

function statusTone(status: BreakGlassRequest["status"]) {
  if (status === "approved") return "success" as const;
  if (status === "denied") return "danger" as const;
  return "warning" as const;
}

function formatTime(raw?: string | null) {
  if (!raw) return "—";
  return raw.replace("T", " ").slice(0, 16);
}

export function BreakGlassPanel() {
  const { t } = useI18n();
  const isAdmin = useIsAdmin();
  const { data: me } = useCurrentUser();
  const tenantRoles = me?.tenant_roles;
  const managedTenants = useMemo(
    () =>
      Object.entries(tenantRoles ?? {})
        .filter(([, role]) => role === "owner" || role === "admin")
        .map(([id]) => Number(id))
        .sort((a, b) => a - b),
    [tenantRoles],
  );
  const { data: tenants } = useTenants();
  const tenantName = (id: number) =>
    tenants?.find((item) => item.id === id)?.name ?? `#${id}`;

  const [managedTenantId, setManagedTenantId] = useState<number | null>(null);
  const activeManagedTenant =
    managedTenantId ?? managedTenants[0] ?? null;
  const listTenantId = isAdmin ? null : activeManagedTenant;
  const canOpen =
    isAdmin || (activeManagedTenant != null && managedTenants.length > 0);
  const requestsQ = useBreakGlassRequests(listTenantId, canOpen);
  const decide = useDecideBreakGlass();

  const [tenantId, setTenantId] = useState<string>("");
  const [scopeType, setScopeType] = useState<"tenant" | "database" | "workspace">(
    "tenant",
  );
  const [scopeId, setScopeId] = useState("");
  const [duration, setDuration] = useState<number>(60);
  const [reason, setReason] = useState("");
  const request = useRequestBreakGlass();

  if (!isAdmin && managedTenants.length === 0) {
    return (
      <Panel>
        <EmptyState
          icon={KeyIcon}
          title={t("admin.breakGlass.noAccess")}
          description={t("admin.breakGlass.noAccessDesc")}
        />
      </Panel>
    );
  }

  const rows = requestsQ.data ?? [];

  return (
    <div className="space-y-4">
      {isAdmin && (
        <Panel title={t("admin.breakGlass.requestTitle")} description={t("admin.breakGlass.requestDesc")}>
          <div className="space-y-3 px-4 py-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Select
                label={t("admin.breakGlass.tenantLabel")}
                value={tenantId}
                onChange={(v) => setTenantId(String(v))}
                placeholder={t("admin.breakGlass.pickTenant")}
                options={(tenants ?? []).map((item) => ({
                  value: String(item.id),
                  label: item.name,
                }))}
              />
              <Select
                label={t("admin.breakGlass.scopeLabel")}
                value={scopeType}
                onChange={(v) =>
                  setScopeType(v as "tenant" | "database" | "workspace")
                }
                options={[
                  { value: "tenant", label: t("admin.breakGlass.scope.tenant") },
                  { value: "database", label: t("admin.breakGlass.scope.database") },
                  { value: "workspace", label: t("admin.breakGlass.scope.workspace") },
                ]}
              />
            </div>
            {scopeType !== "tenant" && (
              <TextInput
                label={t("admin.breakGlass.scopeIdLabel")}
                value={scopeId}
                onChange={(e) => setScopeId(e.target.value)}
                placeholder={t("admin.breakGlass.scopeIdPlaceholder")}
              />
            )}
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_10rem]">
              <TextArea
                label={t("admin.breakGlass.reasonLabel")}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                rows={2}
                placeholder={t("admin.breakGlass.reasonPlaceholder")}
              />
              <Select
                label={t("admin.breakGlass.durationLabel")}
                value={duration}
                onChange={(v) => setDuration(Number(v))}
                options={[15, 30, 60, 120].map((n) => ({
                  value: n,
                  label: t("admin.breakGlass.minutes", { n }),
                }))}
              />
            </div>
            <div className="flex justify-end">
              <button
                type="button"
                className="a-btn a-btn-primary !py-1.5 text-[12px]"
                disabled={
                  !tenantId ||
                  reason.trim().length < 4 ||
                  (scopeType !== "tenant" && !scopeId.trim()) ||
                  request.isPending
                }
                onClick={() =>
                  request.mutate(
                    {
                      tenant_id: Number(tenantId),
                      reason: reason.trim(),
                      scope_type: scopeType,
                      scope_id: scopeType === "tenant" ? null : scopeId.trim(),
                      duration_minutes: duration,
                    },
                    {
                      onSuccess: () => {
                        setReason("");
                        setScopeId("");
                      },
                    },
                  )
                }
              >
                {t("admin.breakGlass.requestAction")}
              </button>
            </div>
          </div>
        </Panel>
      )}

      <Panel
        title={t("admin.breakGlass.listTitle")}
        description={t("admin.breakGlass.listDesc")}
        actions={
          !isAdmin && managedTenants.length > 1 ? (
            <Select
              aria-label={t("admin.breakGlass.tenantFilter")}
              value={activeManagedTenant ?? ""}
              onChange={(v) => setManagedTenantId(Number(v))}
              options={managedTenants.map((id) => ({
                value: id,
                label: tenantName(id),
              }))}
              className="!w-auto !py-1 text-[11px]"
              panelClassName="w-44"
            />
          ) : undefined
        }
      >
        <div className="px-4 py-3">
          {requestsQ.isLoading ? (
            <Loading label={t("admin.breakGlass.loading")} />
          ) : requestsQ.isError ? (
            <p className="text-[12px] text-danger">
              {t("admin.breakGlass.loadFailed", {
                msg: (requestsQ.error as Error).message,
              })}
            </p>
          ) : !rows.length ? (
            <EmptyState
              icon={KeyIcon}
              title={t("admin.breakGlass.empty")}
              description={t("admin.breakGlass.emptyDesc")}
            />
          ) : (
            <ul className="divide-y divide-line-subtle">
              {rows.map((row) => {
                const canDecide =
                  row.status === "pending" && managedTenants.includes(row.tenant_id);
                const scopeText =
                  row.scope_type === "tenant"
                    ? t(SCOPE_LABEL[row.scope_type])
                    : `${t(SCOPE_LABEL[row.scope_type])} ${row.scope_id ?? ""}`;
                return (
                  <li key={row.id} className="py-3 first:pt-0 last:pb-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusBadge tone={statusTone(row.status)}>
                        {t(STATUS_LABEL[row.status])}
                      </StatusBadge>
                      <span className="text-[--text-sm] font-medium text-ink">
                        {tenantName(row.tenant_id)}
                      </span>
                      <span className="text-[11px] text-ink-subtle">
                        {scopeText} · {t("admin.breakGlass.minutes", {
                          n: Number(row.meta?.requested_minutes ?? 60),
                        })}
                      </span>
                      <span className="ml-auto text-[11px] text-ink-subtle tnum">
                        {formatTime(row.created_at)}
                      </span>
                    </div>
                    <p className="mt-1 whitespace-pre-wrap text-[12px] leading-relaxed text-ink-muted">
                      {row.reason}
                    </p>
                    {row.expires_at && row.status === "approved" && (
                      <p className="mt-1 text-[11px] text-ink-subtle tnum">
                        {t("admin.breakGlass.validUntil", {
                          time: formatTime(row.expires_at),
                        })}
                      </p>
                    )}
                    {canDecide && (
                      <div className="mt-2 flex justify-end gap-1.5">
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-1 text-[11px]"
                          disabled={decide.isPending}
                          onClick={() =>
                            decide.mutate({
                              requestId: row.id,
                              approve: false,
                            })
                          }
                        >
                          {t("admin.breakGlass.deny")}
                        </button>
                        <button
                          type="button"
                          className="a-btn a-btn-primary !py-1 text-[11px]"
                          disabled={decide.isPending}
                          onClick={() =>
                            decide.mutate({
                              requestId: row.id,
                              approve: true,
                              ttlMinutes: Number(
                                row.meta?.requested_minutes ?? 60,
                              ),
                            })
                          }
                        >
                          {t("admin.breakGlass.approve")}
                        </button>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </Panel>
    </div>
  );
}
