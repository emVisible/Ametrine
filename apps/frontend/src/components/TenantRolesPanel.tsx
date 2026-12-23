// src/components/TenantRolesPanel.tsx
// 租户成员角色/密级与自定义角色（能力包）管理；仅展示当前用户有权治理的租户。
import { useMemo, useState } from "react";
import { useConfirm } from "../hooks/useConfirm";
import { useCurrentUser, useIsAdmin } from "../hooks/useAuth";
import {
  useCreateTenantRole,
  useDeleteTenantRole,
  useTenantMembers,
  useTenantRoles,
  useTenants,
  useUpdateMember,
  useUpdateTenantRole,
} from "../hooks/queries";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import type { TenantMemberInfo, TenantRoleInfo } from "../types/knowledge";
import {
  Loading,
  Panel,
  Select,
  StatusBadge,
  TextInput,
  Toggle,
} from "./ui";
import { PlusIcon, TrashIcon } from "./icons";
import {
  CAP_ACL_MANAGE,
  CAP_BREAK_GLASS_APPROVE,
  CAP_KB_MANAGE_ALL,
  CAP_KB_READ_ALL,
  CAP_KB_WRITE_ALL,
  CAP_MEMBERS_MANAGE,
  CAP_SETTINGS_MANAGE,
  CAP_SHARES_MANAGE,
} from "../utils/capabilities";

const CAPABILITIES: { value: string; labelKey: MsgKey }[] = [
  { value: CAP_MEMBERS_MANAGE, labelKey: "admin.tenantRoles.capMembersManage" },
  { value: CAP_SETTINGS_MANAGE, labelKey: "admin.tenantRoles.capSettingsManage" },
  { value: CAP_ACL_MANAGE, labelKey: "admin.tenantRoles.capAclManage" },
  { value: CAP_SHARES_MANAGE, labelKey: "admin.tenantRoles.capSharesManage" },
  {
    value: CAP_BREAK_GLASS_APPROVE,
    labelKey: "admin.tenantRoles.capBreakGlassApprove",
  },
  { value: CAP_KB_READ_ALL, labelKey: "admin.tenantRoles.capKbReadAll" },
  { value: CAP_KB_WRITE_ALL, labelKey: "admin.tenantRoles.capKbWriteAll" },
  { value: CAP_KB_MANAGE_ALL, labelKey: "admin.tenantRoles.capKbManageAll" },
];

const CAP_LABEL: Record<string, MsgKey> = Object.fromEntries(
  CAPABILITIES.map((item) => [item.value, item.labelKey]),
);

const ROLE_OPTIONS: { value: string; labelKey: MsgKey }[] = [
  { value: "owner", labelKey: "admin.tenantRoles.roleOwner" },
  { value: "admin", labelKey: "admin.tenantRoles.roleAdmin" },
  { value: "member", labelKey: "admin.tenantRoles.roleMember" },
];

const CLEARANCE_OPTIONS: { value: string; labelKey: MsgKey }[] = [
  { value: "public", labelKey: "admin.acl.classification.public" },
  { value: "internal", labelKey: "admin.acl.classification.internal" },
  { value: "confidential", labelKey: "admin.acl.classification.confidential" },
  { value: "restricted", labelKey: "admin.acl.classification.restricted" },
];

function CapabilityList({ items }: { items: string[] }) {
  const { t } = useI18n();
  if (!items.length) {
    return (
      <span className="text-[11px] text-ink-subtle">
        {t("admin.tenantRoles.noCapabilities")}
      </span>
    );
  }
  return (
    <span className="flex flex-wrap gap-1">
      {items.map((cap) => (
        <StatusBadge key={cap} tone="neutral">
          {t(CAP_LABEL[cap] ?? "admin.tenantRoles.capMembersManage")}
        </StatusBadge>
      ))}
    </span>
  );
}

function MemberCard({
  tenantId,
  member,
  customRoles,
}: {
  tenantId: number;
  member: TenantMemberInfo;
  customRoles: TenantRoleInfo[];
}) {
  const { t } = useI18n();
  const update = useUpdateMember();
  const capabilities = member.capabilities ?? [];
  const customValue = member.custom_role_id != null ? String(member.custom_role_id) : "";
  return (
    <li className="rounded-[--radius-md] border border-line bg-surface px-3 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 truncate text-[--text-sm] font-medium text-ink">
          {member.name}
        </span>
        <span className="flex items-center gap-1.5">
          <Select
            aria-label={`${t("admin.tenantRoles.roleLabel")} · ${member.name}`}
            value={member.role}
            disabled={update.isPending}
            options={ROLE_OPTIONS.map((o) => ({
              value: o.value,
              label: t(o.labelKey),
            }))}
            onChange={(v) => {
              if (String(v) === member.role) return;
              update.mutate({
                tenantId,
                userId: member.user_id,
                role: String(v),
              });
            }}
            className="!w-auto !py-1 text-[11px]"
            panelClassName="w-32"
          />
          <Select
            aria-label={`${t("admin.tenantRoles.clearanceLabel")} · ${member.name}`}
            value={member.clearance || "internal"}
            disabled={update.isPending}
            options={CLEARANCE_OPTIONS.map((o) => ({
              value: o.value,
              label: t(o.labelKey),
            }))}
            onChange={(v) => {
              if (String(v) === (member.clearance || "internal")) return;
              update.mutate({
                tenantId,
                userId: member.user_id,
                clearance: String(v),
              });
            }}
            className="!w-auto !py-1 text-[11px]"
            panelClassName="w-36"
          />
          {customRoles.length > 0 && (
            <Select
              aria-label={`${t("admin.tenantRoles.customRoleLabel")} · ${member.name}`}
              value={customValue}
              disabled={update.isPending}
              options={[
                { value: "", label: t("admin.tenantRoles.customRoleNone") },
                ...customRoles.map((role) => ({
                  value: String(role.id),
                  label: role.name,
                })),
              ]}
              onChange={(v) => {
                const raw = String(v);
                const next = raw === "" ? null : Number(raw);
                if (next === (member.custom_role_id ?? null)) return;
                update.mutate({
                  tenantId,
                  userId: member.user_id,
                  custom_role_id: next,
                });
              }}
              className="!w-auto !py-1 text-[11px]"
              panelClassName="w-44"
            />
          )}
        </span>
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
        <span className="text-[11px] text-ink-subtle">
          {t("admin.tenantRoles.capabilitiesLabel")}
        </span>
        <CapabilityList items={capabilities} />
      </div>
    </li>
  );
}

function CustomRoleCard({
  tenantId,
  role,
}: {
  tenantId: number;
  role: TenantRoleInfo;
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const update = useUpdateTenantRole();
  const remove = useDeleteTenantRole();
  const [permissions, setPermissions] = useState<Set<string>>(
    () => new Set(role.permissions),
  );
  const saved = new Set(role.permissions);
  const dirty =
    permissions.size !== saved.size ||
    [...permissions].some((item) => !saved.has(item));
  const toggle = (cap: string, on: boolean) =>
    setPermissions((prev) => {
      const next = new Set(prev);
      if (on) next.add(cap);
      else next.delete(cap);
      return next;
    });

  return (
    <li className="rounded-[--radius-md] border border-line bg-surface px-3 py-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-[--text-sm] font-medium text-ink">
            {role.name}
          </span>
          <StatusBadge tone="neutral">
            {t("admin.tenantRoles.rolePermissions")}
          </StatusBadge>
        </div>
        <button
          type="button"
          className="a-btn a-btn-ghost !px-1.5 !py-1 text-[11px] text-danger"
          aria-label={t("admin.tenantRoles.deleteRole")}
          disabled={remove.isPending || update.isPending}
          onClick={() =>
            confirm({
              title: t("admin.tenantRoles.deleteRoleTitle", { name: role.name }),
              message: t("admin.tenantRoles.deleteRoleMsg"),
              confirmLabel: t("admin.tenantRoles.deleteRoleConfirm"),
              tone: "danger",
            }).then(
              (ok) =>
                ok &&
                role.id != null &&
                remove.mutate({ tenantId, roleId: role.id }),
            )
          }
        >
          <TrashIcon className="h-3.5 w-3.5" />
          <span className="sr-only">{t("admin.tenantRoles.deleteRole")}</span>
        </button>
      </div>
      <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
        {CAPABILITIES.map((cap) => (
          <Toggle
            key={cap.value}
            checked={permissions.has(cap.value)}
            disabled={update.isPending}
            label={t(cap.labelKey)}
            onChange={(on) => toggle(cap.value, on)}
          />
        ))}
      </div>
      <div className="mt-2 flex justify-end">
        <button
          type="button"
          className="a-btn a-btn-outline !py-1 text-[11px]"
          disabled={!dirty || update.isPending || role.id == null}
          onClick={() =>
            role.id != null &&
            update.mutate({
              tenantId,
              roleId: role.id,
              permissions: [...permissions].sort(),
            })
          }
        >
          {update.isPending ? t("common.saving") : t("admin.tenantRoles.savePermissions")}
        </button>
      </div>
    </li>
  );
}

export function TenantRolesPanel() {
  const { t } = useI18n();
  const isAdmin = useIsAdmin();
  const { data: me } = useCurrentUser();
  const { data: tenants } = useTenants();
  const [selected, setSelected] = useState<number | null>(null);
  const [roleName, setRoleName] = useState("");
  const [rolePermissions, setRolePermissions] = useState<Set<string>>(
    () => new Set(),
  );
  const createRole = useCreateTenantRole();

  const capsByTenant = useMemo(
    () => me?.tenant_capabilities ?? {},
    [me?.tenant_capabilities],
  );
  const available = useMemo(() => {
    const list = tenants ?? [];
    if (isAdmin) return list;
    return list.filter((tenant) => {
      const caps = capsByTenant[String(tenant.id)] ?? [];
      return (
        caps.includes(CAP_MEMBERS_MANAGE) || caps.includes(CAP_SETTINGS_MANAGE)
      );
    });
  }, [capsByTenant, isAdmin, tenants]);

  const defaultTenant =
    available.find((item) => item.id === (me?.active_tenant_id ?? me?.tenant_id))
      ?.id ??
    available[0]?.id ??
    null;
  const tenantId = selected ?? defaultTenant;
  const tenantCaps =
    tenantId != null ? capsByTenant[String(tenantId)] ?? [] : [];
  const canMembers = isAdmin || tenantCaps.includes(CAP_MEMBERS_MANAGE);
  const canSettings = isAdmin || tenantCaps.includes(CAP_SETTINGS_MANAGE);
  const canRoles = canMembers || canSettings;

  const membersQ = useTenantMembers(tenantId, canMembers);
  const rolesQ = useTenantRoles(tenantId, canRoles);

  if (!isAdmin && available.length === 0) return null;

  const roles = rolesQ.data ?? [];
  const customRoles = roles.filter((role) => !role.builtin && role.id != null);
  const members = membersQ.data ?? [];

  return (
    <Panel
      title={t("admin.tenantRoles.title")}
      description={t("admin.tenantRoles.desc")}
      actions={
        available.length > 1 ? (
          <Select
            aria-label={t("admin.tenantRoles.tenantLabel")}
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
          {t("admin.tenantRoles.noTenant")}
        </p>
      ) : rolesQ.isLoading || (canMembers && membersQ.isLoading) ? (
        <Loading label={t("admin.tenantRoles.loading")} />
      ) : rolesQ.isError || (canMembers && membersQ.isError) ? (
        <p className="px-4 py-5 text-center text-[12px] text-danger">
          {t("admin.tenantRoles.loadFailed", {
            msg:
              ((rolesQ.error ?? membersQ.error) as Error)?.message ?? "",
          })}
        </p>
      ) : (
        <div className="space-y-4 px-4 py-4">
          {canMembers && (
            <section>
              <h3 className="mb-1.5 text-[--text-sm] font-medium text-ink">
                {t("admin.tenantRoles.membersTitle")}
              </h3>
              <p className="mb-2 text-[11px] leading-relaxed text-ink-subtle">
                {t("admin.tenantRoles.clearanceHint")}
              </p>
              {members.length === 0 ? (
                <p className="rounded-[--radius-md] border border-dashed border-line px-3 py-4 text-center text-[11px] text-ink-subtle">
                  {t("admin.tenantRoles.membersEmpty")}
                </p>
              ) : (
                <ul className="space-y-2">
                  {members.map((member) => (
                    <MemberCard
                      key={member.user_id}
                      tenantId={tenantId}
                      member={member}
                      customRoles={customRoles}
                    />
                  ))}
                </ul>
              )}
            </section>
          )}

          {canRoles && (
            <section className="border-t border-line-subtle pt-3">
              <h3 className="text-[--text-sm] font-medium text-ink">
                {t("admin.tenantRoles.rolesTitle")}
              </h3>
              <p className="mt-0.5 text-[11px] leading-relaxed text-ink-subtle">
                {t("admin.tenantRoles.rolesDesc")}
              </p>
              <ul className="mt-2 space-y-1.5">
                {roles
                  .filter((role) => role.builtin)
                  .map((role) => (
                    <li
                      key={role.name}
                      className="flex flex-wrap items-center gap-2 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2"
                    >
                      <span className="text-[--text-sm] font-medium text-ink">
                        {role.name}
                      </span>
                      <StatusBadge tone="neutral">
                        {t("admin.tenantRoles.builtinBadge")}
                      </StatusBadge>
                      <CapabilityList items={role.permissions} />
                    </li>
                  ))}
                {customRoles.map((role) => (
                  <CustomRoleCard
                    key={`${role.id}-${JSON.stringify(role.permissions)}`}
                    tenantId={tenantId}
                    role={role}
                  />
                ))}
              </ul>
              {customRoles.length === 0 && (
                <p className="mt-2 rounded-[--radius-md] border border-dashed border-line px-3 py-3 text-center text-[11px] text-ink-subtle">
                  {t("admin.tenantRoles.rolesEmpty")}
                </p>
              )}
              {canSettings && (
                <div className="mt-3 rounded-[--radius-md] border border-line bg-surface-sunken p-3">
                  <TextInput
                    label={t("admin.tenantRoles.newRoleName")}
                    value={roleName}
                    onChange={(e) => setRoleName(e.target.value)}
                    placeholder={t("admin.tenantRoles.newRolePlaceholder")}
                    className="!py-1 text-[12px]"
                  />
                  <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
                    {CAPABILITIES.map((cap) => (
                      <Toggle
                        key={cap.value}
                        checked={rolePermissions.has(cap.value)}
                        disabled={createRole.isPending}
                        label={t(cap.labelKey)}
                        onChange={(on) =>
                          setRolePermissions((prev) => {
                            const next = new Set(prev);
                            if (on) next.add(cap.value);
                            else next.delete(cap.value);
                            return next;
                          })
                        }
                      />
                    ))}
                  </div>
                  <div className="mt-2 flex justify-end">
                    <button
                      type="button"
                      className="a-btn a-btn-primary !py-1.5 text-[12px]"
                      disabled={!roleName.trim() || createRole.isPending}
                      onClick={() =>
                        createRole.mutate(
                          {
                            tenantId,
                            name: roleName.trim(),
                            permissions: [...rolePermissions].sort(),
                          },
                          {
                            onSuccess: () => {
                              setRoleName("");
                              setRolePermissions(new Set());
                            },
                          },
                        )
                      }
                    >
                      <PlusIcon className="h-3.5 w-3.5" />
                      {t("admin.tenantRoles.createRole")}
                    </button>
                  </div>
                </div>
              )}
            </section>
          )}
        </div>
      )}
    </Panel>
  );
}
