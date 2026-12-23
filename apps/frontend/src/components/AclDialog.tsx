// src/components/AclDialog.tsx
// 资源 ACL 管理弹层：继承开关、显式授权、授权组与重分块待复核。
// 复用知识库控制台已有的 Modal / Select / Toggle / StatusBadge，不另造弹层体系。
import { useState } from "react";
import { useConfirm } from "../hooks/useConfirm";
import { useCurrentUser, useIsAdmin } from "../hooks/useAuth";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import {
  useAclPendingReview,
  useAclPrincipals,
  useAclRelations,
  useAclResource,
  useAddGroupMember,
  useCreateAclGroup,
  useDeleteAclGroup,
  useGrantAcl,
  useRemoveGroupMember,
  useRevokeAcl,
  useSetAclClassification,
  useSetAclInherit,
} from "../hooks/queries";
import type {
  AclGroup,
  AclPrincipalUser,
  AclRelation,
  AclRelationLevel,
  AclResourceType,
  ClassificationLevel,
} from "../types/knowledge";
import {
  ErrorState,
  Loading,
  Modal,
  Select,
  StatusBadge,
  TextInput,
  Toggle,
} from "./ui";
import { PlusIcon, ShieldIcon, TrashIcon } from "./icons";
import { CAP_ACL_MANAGE } from "../utils/capabilities";

const RESOURCE_LABEL: Record<AclResourceType, MsgKey> = {
  database: "admin.acl.resource.database",
  collection: "admin.acl.resource.collection",
  document: "admin.acl.resource.document",
  chunk: "admin.acl.resource.chunk",
  workspace: "admin.acl.resource.workspace",
};

const RELATION_LABEL: Record<AclRelationLevel, MsgKey> = {
  read: "admin.acl.relation.read",
  write: "admin.acl.relation.write",
  manage: "admin.acl.relation.manage",
  owner: "admin.acl.relation.owner",
};

const RELATION_OPTIONS: { value: AclRelationLevel; labelKey: MsgKey }[] = [
  { value: "read", labelKey: "admin.acl.relation.read" },
  { value: "write", labelKey: "admin.acl.relation.write" },
  { value: "manage", labelKey: "admin.acl.relation.manage" },
  { value: "owner", labelKey: "admin.acl.relation.owner" },
];

const CLASSIFICATION_OPTIONS: { value: ClassificationLevel; labelKey: MsgKey }[] = [
  { value: "public", labelKey: "admin.acl.classification.public" },
  { value: "internal", labelKey: "admin.acl.classification.internal" },
  { value: "confidential", labelKey: "admin.acl.classification.confidential" },
  { value: "restricted", labelKey: "admin.acl.classification.restricted" },
];

function classificationTone(
  level: ClassificationLevel | null | undefined,
): "neutral" | "warning" | "danger" {
  if (level === "confidential") return "warning";
  if (level === "restricted") return "danger";
  return "neutral";
}

function relationTone(relation: AclRelationLevel): "neutral" | "accent" | "success" | "warning" {
  if (relation === "read") return "neutral";
  if (relation === "write") return "accent";
  if (relation === "manage") return "success";
  return "warning";
}

function AclGroupRow({
  group,
  users,
}: {
  group: AclGroup;
  users: AclPrincipalUser[];
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const [pick, setPick] = useState<string>("");
  const removeMember = useRemoveGroupMember();
  const addMember = useAddGroupMember();
  const deleteGroup = useDeleteAclGroup();
  const candidates = users.filter(
    (u) => !group.members.some((m) => m.user_id === u.id),
  );

  return (
    <li className="rounded-[--radius-md] border border-line bg-surface p-2.5">
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate text-[--text-sm] font-medium text-ink">
          {group.name}
        </span>
        <span className="shrink-0 text-[11px] text-ink-subtle tnum">
          {t("admin.acl.memberCount", { n: group.members.length })}
        </span>
        <button
          type="button"
          className="a-btn a-btn-ghost !px-1.5 !py-1 text-danger"
          aria-label={t("admin.acl.deleteGroupAria", { name: group.name })}
          disabled={deleteGroup.isPending}
          onClick={() =>
            confirm({
              title: t("admin.acl.deleteGroupTitle", { name: group.name }),
              message: t("admin.acl.deleteGroupMsg"),
              confirmLabel: t("admin.acl.deleteGroupAction"),
              tone: "danger",
            }).then((ok) => ok && deleteGroup.mutate(group.id))
          }
        >
          <TrashIcon className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="mt-2 flex flex-wrap gap-1.5">
        {group.members.map((member) => (
          <span
            key={member.user_id}
            className="inline-flex items-center gap-1 rounded-full border border-line bg-surface-sunken py-0.5 pl-2 pr-0.5 text-[11px] text-ink-muted"
          >
            {member.name}
            <button
              type="button"
              aria-label={t("admin.acl.removeGroupMemberAria", {
                name: member.name,
                group: group.name,
              })}
              disabled={removeMember.isPending}
              onClick={() =>
                removeMember.mutate({ groupId: group.id, userId: member.user_id })
              }
              className="rounded-full p-0.5 text-ink-subtle hover:bg-surface-hover hover:text-danger"
            >
              <span aria-hidden>×</span>
            </button>
          </span>
        ))}
        {!group.members.length && (
          <span className="text-[11px] text-ink-subtle">
            {t("admin.acl.groupNoMembers")}
          </span>
        )}
      </div>

      {candidates.length > 0 && (
        <div className="mt-2 flex flex-wrap items-end gap-1.5">
          <Select
            aria-label={t("admin.acl.addGroupMember", { group: group.name })}
            value={pick}
            onChange={(v) => setPick(String(v))}
            placeholder={t("admin.acl.addGroupMember", { group: group.name })}
            className="!w-auto !py-1 text-[11px]"
            panelClassName="w-52"
            options={candidates.map((u) => ({
              value: String(u.id),
              label: u.name,
            }))}
          />
          <button
            type="button"
            className="a-btn a-btn-outline !py-1 text-[11px]"
            disabled={!pick || addMember.isPending}
            onClick={() => {
              if (!pick) return;
              addMember.mutate(
                { groupId: group.id, userId: Number(pick) },
                { onSuccess: () => setPick("") },
              );
            }}
          >
            <PlusIcon className="h-3.5 w-3.5" />
            {t("admin.acl.addMember")}
          </button>
        </div>
      )}
    </li>
  );
}

function AclDialogInner({
  onClose,
  resourceType,
  resourceId,
  title,
  documentId,
}: {
  onClose: () => void;
  resourceType: AclResourceType;
  resourceId: string;
  title: string;
  documentId?: string;
}) {
  const { t } = useI18n();
  const isAdmin = useIsAdmin();
  const { data: me } = useCurrentUser();
  const resourceQ = useAclResource(resourceType, resourceId, true);
  const relationsQ = useAclRelations(resourceType, resourceId, true);
  const resource = resourceQ.data;
  const tenantId = resource?.tenant_id ?? null;
  const principalsQ = useAclPrincipals(tenantId, tenantId != null);
  const principalUsers = principalsQ.data?.users ?? [];
  const groups = principalsQ.data?.groups ?? [];
  const tenantCaps =
    tenantId != null ? me?.tenant_capabilities?.[String(tenantId)] ?? [] : [];
  const canReviewPending =
    resourceType === "document" &&
    !!documentId &&
    (tenantId != null ? tenantCaps.includes(CAP_ACL_MANAGE) : isAdmin);
  const pendingQ = useAclPendingReview(
    canReviewPending ? (documentId as string) : null,
    canReviewPending,
  );

  const setInherit = useSetAclInherit();
  const setClass = useSetAclClassification();
  const grant = useGrantAcl();
  const revoke = useRevokeAcl();
  const createGroup = useCreateAclGroup();
  const [classificationDraft, setClassificationDraft] = useState<string | null>(
    null,
  );
  const classification =
    classificationDraft ?? resource?.classification ?? "";

  const [subjectType, setSubjectType] = useState<"user" | "group">("user");
  const [subjectId, setSubjectId] = useState<string>("");
  const [relation, setRelation] = useState<AclRelationLevel>("read");
  const [groupName, setGroupName] = useState("");
  const [showGroups, setShowGroups] = useState(false);

  const subjectOptions =
    subjectType === "user"
      ? principalUsers.map((u) => ({
          value: String(u.id),
          label: u.is_active ? u.name : `${u.name} (${t("common.disabled")})`,
        }))
      : groups.map((g) => ({ value: g.id, label: g.name }));

  const subjectLabel = (rel: AclRelation) => {
    if (rel.subject_type === "user") {
      return (
        principalUsers.find((u) => String(u.id) === rel.subject_id)?.name ??
        `#${rel.subject_id}`
      );
    }
    return (
      groups.find((g) => g.id === rel.subject_id)?.name ??
      t("admin.acl.subjectUnknown", { id: rel.subject_id.slice(0, 8) })
    );
  };

  const relations = relationsQ.data ?? [];
  const pending = pendingQ.data ?? [];

  return (
    <Modal
      open
      onClose={onClose}
      title={t("admin.acl.title")}
      description={`${t(RESOURCE_LABEL[resourceType])} · ${title}`}
      width="max-w-2xl"
    >
      {resourceQ.isLoading ? (
        <Loading label={t("admin.acl.loading")} />
      ) : resourceQ.isError || !resource ? (
        <ErrorState
          title={t("admin.acl.loadFailed")}
          error={resourceQ.error}
          onRetry={() => void resourceQ.refetch()}
        />
      ) : (
        <div className="space-y-4">
          {resourceType !== "database" &&
            resource.inherit_acl !== null &&
            (resourceType === "collection" ||
              resourceType === "document" ||
              resourceType === "chunk") && (
              <div className="flex items-start justify-between gap-3 rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[--text-sm] font-medium text-ink">
                      {t("admin.acl.inheritLabel")}
                    </span>
                    {resource.pending_review && (
                      <StatusBadge tone="warning">
                        {t("admin.acl.pendingBadge")}
                      </StatusBadge>
                    )}
                  </div>
                  <p className="mt-0.5 text-[11px] leading-relaxed text-ink-subtle">
                    {resource.inherit_acl
                      ? t("admin.acl.inheritOnHint")
                      : t("admin.acl.inheritOffHint")}
                  </p>
                </div>
                <Toggle
                  checked={resource.inherit_acl}
                  disabled={setInherit.isPending}
                  label={t("admin.acl.inheritToggle")}
                  onChange={(value) =>
                    setInherit.mutate({
                      resourceType: resourceType as "collection" | "document" | "chunk",
                      resourceId,
                      inheritAcl: value,
                    })
                  }
                />
              </div>
            )}

          {(resourceType === "database" ||
            resourceType === "collection" ||
            resourceType === "document") &&
            resource.classification != null && (
              <section className="rounded-[--radius-md] border border-line bg-surface-sunken px-3 py-2.5">
                <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-[--text-sm] font-medium text-ink">
                    {t("admin.acl.classificationTitle")}
                  </h3>
                  {resource.effective_classification && (
                    <StatusBadge
                      tone={classificationTone(
                        resource.effective_classification,
                      )}
                    >
                      {t("admin.acl.classificationEffective", {
                        level: t(
                          `admin.acl.classification.${resource.effective_classification}` as MsgKey,
                        ),
                      })}
                    </StatusBadge>
                  )}
                </div>
                <p className="text-[11px] leading-relaxed text-ink-subtle">
                  {t("admin.acl.classificationDesc")}
                </p>
                <div className="mt-2 flex flex-wrap items-end gap-2">
                  <Select
                    label={t("admin.acl.classificationLabel")}
                    value={classification}
                    onChange={(value) => setClassificationDraft(String(value))}
                    options={CLASSIFICATION_OPTIONS.map((o) => ({
                      value: o.value,
                      label: t(o.labelKey),
                    }))}
                    className="!w-40 !py-1 text-[12px]"
                    panelClassName="w-44"
                  />
                  <button
                    type="button"
                    className="a-btn a-btn-primary !py-1.5 text-[12px]"
                    disabled={
                      !classification ||
                      classification === resource.classification ||
                      setClass.isPending
                    }
                    onClick={() =>
                      setClass.mutate({
                        resourceType: resourceType as
                          | "database"
                          | "collection"
                          | "document",
                        resourceId,
                        classification,
                      })
                    }
                  >
                    {t("admin.acl.classificationSave")}
                  </button>
                </div>
              </section>
            )}

          {resource.pending_review && (
            <div className="rounded-[--radius-md] border border-warning-border bg-warning-soft px-3 py-2 text-[11px] leading-relaxed text-ink">
              {t("admin.acl.pendingReason")}
            </div>
          )}

          {canReviewPending && pending.length > 0 && (
            <section>
              <div className="mb-1.5">
                <h3 className="text-[--text-sm] font-medium text-ink">
                  {t("admin.acl.pendingTitle")}
                  <span className="ml-1.5 text-[11px] font-normal text-warning tnum">
                    {pending.length}
                  </span>
                </h3>
                <p className="text-[11px] leading-relaxed text-ink-subtle">
                  {t("admin.acl.pendingDesc")}
                </p>
              </div>
              <ol className="space-y-1.5">
                {pending.map((item) => (
                  <li
                    key={item.chunk_id}
                    className="rounded-[--radius-md] border border-warning-border bg-surface p-2.5"
                  >
                    <div className="mb-1 flex items-center gap-2 text-[11px] text-ink-subtle tnum">
                      <StatusBadge tone="warning">
                        {t("admin.acl.pendingChunkId", { id: item.chunk_id })}
                      </StatusBadge>
                      <span className="truncate">
                        {t("admin.acl.pendingChars", { n: item.content.length })}
                      </span>
                    </div>
                    <p className="line-clamp-2 whitespace-pre-wrap text-[12px] leading-relaxed text-ink-muted">
                      {item.content}
                    </p>
                    <div className="mt-2 flex justify-end gap-1.5">
                      <button
                        type="button"
                        className="a-btn a-btn-outline !py-1 text-[11px]"
                        disabled={setInherit.isPending}
                        onClick={() =>
                          setInherit.mutate({
                            resourceType: "chunk",
                            resourceId: item.resource_id,
                            inheritAcl: false,
                          })
                        }
                      >
                        {t("admin.acl.pendingKeep")}
                      </button>
                      <button
                        type="button"
                        className="a-btn a-btn-primary !py-1 text-[11px]"
                        disabled={setInherit.isPending}
                        onClick={() =>
                          setInherit.mutate({
                            resourceType: "chunk",
                            resourceId: item.resource_id,
                            inheritAcl: true,
                          })
                        }
                      >
                        {t("admin.acl.pendingRestore")}
                      </button>
                    </div>
                  </li>
                ))}
              </ol>
            </section>
          )}

          <section>
            <div className="mb-1.5 flex items-baseline justify-between gap-2">
              <h3 className="text-[--text-sm] font-medium text-ink">
                {t("admin.acl.grantsTitle")}
              </h3>
              <span className="text-[11px] text-ink-subtle">{relations.length}</span>
            </div>
            {relationsQ.isLoading ? (
              <Loading label={t("admin.acl.loading")} />
            ) : relationsQ.isError ? (
              <ErrorState error={relationsQ.error} onRetry={() => void relationsQ.refetch()} />
            ) : !relations.length ? (
              <p className="rounded-[--radius-md] border border-dashed border-line px-3 py-4 text-center text-[11px] text-ink-subtle">
                {t("admin.acl.grantsEmpty")}
              </p>
            ) : (
              <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line">
                {relations.map((rel) => (
                  <li key={rel.id} className="flex items-center gap-2 px-3 py-2">
                    <StatusBadge tone={rel.subject_type === "group" ? "accent" : "neutral"}>
                      {rel.subject_type === "group"
                        ? t("admin.acl.subjectType.group")
                        : t("admin.acl.subjectType.user")}
                    </StatusBadge>
                    <span className="min-w-0 flex-1 truncate text-[--text-sm] text-ink">
                      {subjectLabel(rel)}
                    </span>
                    <StatusBadge tone={relationTone(rel.relation)}>
                      {t(RELATION_LABEL[rel.relation])}
                    </StatusBadge>
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-2 !py-1 text-[11px] text-danger"
                      disabled={revoke.isPending}
                      onClick={() => revoke.mutate(rel.id)}
                    >
                      {t("admin.acl.revoke")}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="rounded-[--radius-md] border border-line bg-surface-sunken p-3">
            <h3 className="mb-2 text-[11px] font-medium text-ink-muted">
              {t("admin.acl.grantTitle")}
            </h3>
            <div className="flex flex-wrap items-end gap-2">
              <Select
                label={t("admin.acl.subjectTypeLabel")}
                value={subjectType}
                onChange={(v) => {
                  setSubjectType(v === "group" ? "group" : "user");
                  setSubjectId("");
                }}
                options={[
                  { value: "user", label: t("admin.acl.subjectType.user") },
                  { value: "group", label: t("admin.acl.subjectType.group") },
                ]}
                className="!w-24 !py-1 text-[12px]"
                panelClassName="w-32"
              />
              <Select
                label={t("admin.acl.subjectLabel")}
                value={subjectId}
                onChange={(v) => setSubjectId(String(v))}
                placeholder={
                  principalsQ.isLoading
                    ? t("common.loading")
                    : subjectType === "user"
                      ? t("admin.acl.pickUser")
                      : t("admin.acl.pickGroup")
                }
                options={subjectOptions}
                disabled={principalsQ.isLoading || subjectOptions.length === 0}
                className="!py-1 text-[12px] min-w-[10rem] flex-1"
                panelClassName="w-56"
              />
              <Select
                label={t("admin.acl.relationLabel")}
                value={relation}
                onChange={(v) => setRelation(v as AclRelationLevel)}
                options={RELATION_OPTIONS.filter(
                  (o) => !(resourceType === "workspace" && o.value === "owner"),
                ).map((o) => ({
                  value: o.value,
                  label: t(o.labelKey),
                }))}
                className="!w-24 !py-1 text-[12px]"
                panelClassName="w-32"
              />
              <button
                type="button"
                className="a-btn a-btn-primary !py-1.5 text-[12px]"
                disabled={!subjectId || grant.isPending}
                onClick={() => {
                  if (!subjectId) return;
                  grant.mutate(
                    {
                      resource_type: resourceType,
                      resource_id: resourceId,
                      relation,
                      subject_type: subjectType,
                      subject_id: subjectId,
                    },
                    { onSuccess: () => setSubjectId("") },
                  );
                }}
              >
                {t("admin.acl.grantAction")}
              </button>
            </div>
            {principalsQ.isError && (
              <p className="mt-1.5 text-[11px] text-danger">
                {t("admin.acl.principalsFailed", {
                  msg: (principalsQ.error as Error).message,
                })}
              </p>
            )}
          </section>

          {tenantId != null && (
            <section>
              <button
                type="button"
                className="flex w-full items-center justify-between rounded-[--radius-md] border border-line bg-surface px-3 py-2 text-left"
                aria-expanded={showGroups}
                onClick={() => setShowGroups((v) => !v)}
              >
                <span>
                  <span className="block text-[--text-sm] font-medium text-ink">
                    {t("admin.acl.groupsTitle")} · {groups.length}
                  </span>
                  <span className="block text-[11px] text-ink-subtle">
                    {t("admin.acl.groupsDesc")}
                  </span>
                </span>
                <span className="text-[11px] text-ink-subtle">
                  {showGroups ? t("ui.collapse") : t("ui.expand")}
                </span>
              </button>
              {showGroups && (
                <div className="mt-2 space-y-2">
                  <div className="flex flex-wrap items-end gap-2">
                    <TextInput
                      label={t("admin.acl.newGroupLabel")}
                      value={groupName}
                      onChange={(e) => setGroupName(e.target.value)}
                      placeholder={t("admin.acl.newGroupPlaceholder")}
                      className="!py-1 text-[12px]"
                    />
                    <button
                      type="button"
                      className="a-btn a-btn-outline !py-1.5 text-[12px]"
                      disabled={!groupName.trim() || createGroup.isPending}
                      onClick={() => {
                        const name = groupName.trim();
                        if (!name) return;
                        createGroup.mutate(
                          { tenantId, name },
                          { onSuccess: () => setGroupName("") },
                        );
                      }}
                    >
                      <PlusIcon className="h-3.5 w-3.5" />
                      {t("admin.acl.createGroup")}
                    </button>
                  </div>
                  {groups.length ? (
                    <ul className="space-y-2">
                      {groups.map((group) => (
                        <AclGroupRow
                          key={group.id}
                          group={group}
                          users={principalUsers}
                        />
                      ))}
                    </ul>
                  ) : (
                    <p className="rounded-[--radius-md] border border-dashed border-line px-3 py-3 text-center text-[11px] text-ink-subtle">
                      {t("admin.acl.groupsEmpty")}
                    </p>
                  )}
                </div>
              )}
            </section>
          )}
        </div>
      )}
    </Modal>
  );
}

export function AclDialog(props: {
  open: boolean;
  onClose: () => void;
  resourceType: AclResourceType;
  resourceId: string;
  title: string;
  documentId?: string;
}) {
  if (!props.open) return null;
  return <AclDialogInner {...props} />;
}

/** 带弹层状态的权限按钮：知识库列表/文档/分块行都能直接放一个。 */
export function AclButton({
  resourceType,
  resourceId,
  title,
  documentId,
  className = "a-btn a-btn-outline !py-1 text-[11px]",
  label,
}: {
  resourceType: AclResourceType;
  resourceId: string;
  title: string;
  documentId?: string;
  className?: string;
  label?: string;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={className}
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOpen(true);
        }}
      >
        <ShieldIcon className="h-3.5 w-3.5" />
        {label ?? t("admin.acl.manage")}
      </button>
      <AclDialog
        open={open}
        onClose={() => setOpen(false)}
        resourceType={resourceType}
        resourceId={resourceId}
        title={title}
        documentId={documentId}
      />
    </>
  );
}
