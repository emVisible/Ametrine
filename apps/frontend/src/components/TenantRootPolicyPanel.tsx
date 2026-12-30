// src/components/TenantRootPolicyPanel.tsx
// 租户工作区允许根策略：服务端共享根白名单之上，租户管理员可收窄共享根范围。
import { useMemo, useState } from "react";
import { useCurrentUser, useIsAdmin } from "../hooks/useAuth";
import {
  useSetTenantRootPolicy,
  useTenantRootPolicy,
  useTenants,
} from "../hooks/queries";
import { useI18n } from "../i18n/context";
import type { TenantRootPolicy } from "../types/knowledge";
import { Loading, Panel, Select, Toggle } from "./ui";
import { CloseIcon, FolderIcon } from "./icons";
import { FolderPickerButton } from "./build/FolderPickerButton";
import { CAP_SETTINGS_MANAGE } from "../utils/capabilities";

function RootPolicyEditor({
  policy,
  tenantId,
}: {
  policy: TenantRootPolicy;
  tenantId: number;
}) {
  const { t } = useI18n();
  const save = useSetTenantRootPolicy();
  const [inherit, setInherit] = useState(policy.allowed_roots === null);
  const [roots, setRoots] = useState<string[]>(
    policy.allowed_roots === null ? [...policy.server_roots] : [...policy.allowed_roots],
  );
  const addRoot = (path: string) => {
    setRoots((current) => (current.includes(path) ? current : [...current, path]));
  };
  const removeRoot = (path: string) => {
    setRoots((current) => current.filter((item) => item !== path));
  };
  const apply = () => {
    const allowed = inherit ? null : roots.map((item) => item.trim()).filter(Boolean);
    save.mutate({ tenantId, allowedRoots: allowed });
  };

  return (
    <div className="space-y-3 px-4 py-4">
      <div className="flex items-start justify-between gap-3 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
        <div className="min-w-0">
          <p className="text-[--text-sm] font-medium text-ink">
            {t("admin.rootPolicy.inheritLabel")}
          </p>
          <p className="mt-0.5 text-[11px] leading-relaxed text-ink-subtle">
            {t("admin.rootPolicy.inheritDesc")}
          </p>
        </div>
        <Toggle
          checked={inherit}
          disabled={save.isPending}
          label={t("admin.rootPolicy.inheritToggle")}
          onChange={(next) => {
            setInherit(next);
            if (!next && roots.length === 0) {
              setRoots([...policy.server_roots]);
            }
          }}
        />
      </div>

      <div className="rounded-[--radius-md] border border-line px-3 py-2.5">
        <p className="text-[11px] font-medium text-ink-muted">
          {t("admin.rootPolicy.serverRootsLabel")}
        </p>
        {policy.server_roots.length ? (
          <ul className="mt-1 space-y-0.5">
            {policy.server_roots.map((root) => (
              <li
                key={root}
                className="flex items-center gap-1.5 font-mono text-[11px] text-ink-muted"
              >
                <FolderIcon className="h-3 w-3 shrink-0 text-ink-subtle" />
                <span className="truncate">{root}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-1 text-[11px] text-ink-subtle">
            {t("admin.rootPolicy.noServerRoots")}
          </p>
        )}
        <p className="mt-2 text-[11px] leading-relaxed text-ink-subtle">
          {t("admin.rootPolicy.managedNote", { root: policy.managed_root })}
        </p>
      </div>

      {!inherit && (
        <div className="space-y-2">
          <div>
            <p className="text-[11px] font-medium text-ink-muted">
              {t("admin.rootPolicy.rootsLabel")}
            </p>
            <p className="mt-0.5 text-[10px] leading-relaxed text-ink-subtle">
              {t("admin.rootPolicy.rootsHint", { max: policy.max_roots })}
            </p>
          </div>
          {roots.length === 0 ? (
            <p className="rounded-[--radius-md] border border-dashed border-line-subtle px-3 py-2 text-[11px] text-ink-subtle">
              {t("admin.rootPolicy.rootsEmpty")}
            </p>
          ) : (
            <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
              {roots.map((root) => (
                <li key={root} className="flex items-center gap-2 px-2.5 py-1.5">
                  <FolderIcon className="h-3 w-3 shrink-0 text-ink-subtle" />
                  <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-ink-muted">
                    {root}
                  </span>
                  <button
                    type="button"
                    aria-label={t("admin.rootPolicy.removeRoot")}
                    title={t("admin.rootPolicy.removeRoot")}
                    className="rounded p-0.5 text-ink-subtle hover:bg-danger-soft hover:text-danger"
                    disabled={save.isPending}
                    onClick={() => removeRoot(root)}
                  >
                    <CloseIcon className="h-3 w-3" />
                  </button>
                </li>
              ))}
            </ul>
          )}
          <FolderPickerButton
            scope="server"
            label={t("admin.rootPolicy.addRoot")}
            disabled={save.isPending || roots.length >= policy.max_roots}
            onPick={addRoot}
          />
          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              onClick={() => setRoots([...policy.server_roots])}
            >
              {t("admin.rootPolicy.fillServerRoots")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              onClick={() => setRoots([])}
            >
              {t("admin.rootPolicy.onlyManaged")}
            </button>
          </div>
        </div>
      )}

      {save.isError && (
        <p role="alert" className="rounded-[--radius-md] border border-danger-border bg-danger-soft px-3 py-2 text-[11px] text-danger">
          {(save.error as Error).message}
        </p>
      )}

      <div className="flex justify-end">
        <button
          type="button"
          className="a-btn a-btn-primary !py-1.5 text-[12px]"
          disabled={save.isPending}
          onClick={apply}
        >
          {save.isPending ? t("common.saving") : t("common.save")}
        </button>
      </div>
    </div>
  );
}

export function TenantRootPolicyPanel() {
  const { t } = useI18n();
  const isAdmin = useIsAdmin();
  const { data: me } = useCurrentUser();
  const tenantCaps = me?.tenant_capabilities;
  const managedTenants = useMemo(
    () =>
      Object.entries(tenantCaps ?? {})
        .filter(([, caps]) => caps.includes(CAP_SETTINGS_MANAGE))
        .map(([id]) => Number(id))
        .sort((a, b) => a - b),
    [tenantCaps],
  );
  const { data: tenants } = useTenants();
  const [selected, setSelected] = useState<number | null>(null);
  const available = isAdmin
    ? (tenants ?? [])
    : (tenants ?? []).filter((item) => managedTenants.includes(item.id));
  const defaultTenant =
    available.find((item) => item.id === (me?.active_tenant_id ?? me?.tenant_id))
      ?.id ??
    available[0]?.id ??
    null;
  const tenantId = selected ?? defaultTenant;
  const policyQ = useTenantRootPolicy(tenantId, tenantId != null);

  if (!isAdmin && managedTenants.length === 0) return null;

  return (
    <Panel
      title={t("admin.rootPolicy.title")}
      description={t("admin.rootPolicy.desc")}
      actions={
        available.length > 1 ? (
          <Select
            aria-label={t("admin.rootPolicy.tenantLabel")}
            value={tenantId ?? ""}
            onChange={(v) => setSelected(Number(v))}
            options={available.map((item) => ({
              value: item.id,
              label: item.name,
            }))}
            className="!w-auto !py-1 text-[11px]"
            panelClassName="w-48"
          />
        ) : undefined
      }
    >
      {tenantId == null ? (
        <p className="px-4 py-5 text-center text-[12px] text-ink-subtle">
          {t("admin.rootPolicy.noTenant")}
        </p>
      ) : policyQ.isLoading ? (
        <Loading label={t("admin.rootPolicy.loading")} />
      ) : policyQ.isError || !policyQ.data ? (
        <p className="px-4 py-5 text-center text-[12px] text-danger">
          {t("admin.rootPolicy.loadFailed", {
            msg: (policyQ.error as Error)?.message ?? "",
          })}
        </p>
      ) : (
        <RootPolicyEditor
          key={`${tenantId}-${JSON.stringify(policyQ.data.allowed_roots)}`}
          policy={policyQ.data}
          tenantId={tenantId}
        />
      )}
    </Panel>
  );
}
