import { useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { buildAPI, type BuildTreeNode } from "../../api/build";
import {
  paAPI,
  type PaBriefPreview,
  type PaProjectDetail,
  type PaProjectSummary,
  type PaUnderstandingClaim,
  type PaUnderstandingCreateBody,
  type PaUnderstandingKind,
  type PaUnderstandingScopeType,
} from "../../api/pa";
import { shareAPI } from "../../api/share";
import { useWorkspace } from "../../workspace/useWorkspace";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import { ErrorNotice } from "../chat";
import { RefreshIcon, SparkIcon } from "../icons";
import {
  EmptyState,
  Modal,
  PageHeader,
  Panel,
  Select,
  StatusBadge,
  TextArea,
  TextInput,
} from "../ui";
import { encryptSharePayload } from "../../utils/e2eeShare";
import {
  buildProjectSnapshot,
  buildUnderstandingDraftPrompt,
  UNDERSTANDING_KIND_KEY,
} from "../../utils/pa";

const KIND_OPTIONS: PaUnderstandingKind[] = [
  "domain_rule",
  "architecture",
  "invariant",
  "command",
  "gotcha",
  "failed_attempt",
  "root_cause",
  "pattern",
];

const SCOPE_TYPE_KEY: Record<PaUnderstandingScopeType, MsgKey> = {
  repo: "pa.understandingScopeRepo",
  path: "pa.understandingScopePath",
  symbol: "pa.understandingScopeSymbol",
  topic: "pa.understandingScopeTopic",
};

const SCOPE_TYPES: PaUnderstandingScopeType[] = ["topic", "path", "symbol", "repo"];

const VERIFICATION_KEY: Record<string, MsgKey> = {
  inferred: "pa.understandingVerificationInferred",
  evidenced: "pa.understandingVerificationEvidenced",
  verified: "pa.understandingVerificationVerified",
};

type ClaimFilter = "all" | "active" | "candidate" | "stale";

export interface WorkbenchMaterial {
  name: string;
  path: string;
  kind: "dir" | "file";
}

function evidenceText(claim: PaUnderstandingClaim): string {
  return claim.evidence
    .map((ev) =>
      ev.path ||
      ev.ref ||
      ev.note ||
      (ev.log_id != null ? `#${ev.log_id}` : ev.type),
    )
    .filter(Boolean)
    .join("、");
}

export interface ProjectWorkbenchViewProps {
  projects: PaProjectSummary[];
  selectedId: string | null;
  onSelectProject: (id: string) => void;
  projectsLoading?: boolean;
  projectsError?: string | null;
  detail?: PaProjectDetail | null;
  detailLoading?: boolean;
  detailError?: string | null;
  brief?: PaBriefPreview | null;
  understandings: PaUnderstandingClaim[];
  understandingsLoading?: boolean;
  materials: WorkbenchMaterial[];
  materialsTruncated?: boolean;
  materialsError?: string | null;
  busy?: boolean;
  notice?: string | null;
  onRefresh?: () => void;
  onSync?: () => void;
  onToggleBrief?: (enabled: boolean) => void;
  onOpenShare?: () => void;
  onAskAmy?: () => void;
  onOpenBuild?: () => void;
  onDraft?: () => void;
  onAddUnderstanding?: (body: PaUnderstandingCreateBody) => Promise<void> | void;
  onConfirmUnderstanding?: (id: string) => Promise<void> | void;
  onRejectUnderstanding?: (id: string) => Promise<void> | void;
  onVerifyUnderstanding?: (id: string) => Promise<void> | void;
  onRetractUnderstanding?: (id: string) => Promise<void> | void;
  onSupersedeUnderstanding?: (id: string, text: string) => Promise<void> | void;
  onDistillUnderstanding?: () => Promise<void> | void;
}

export function ProjectWorkbenchView({
  projects,
  selectedId,
  onSelectProject,
  projectsLoading = false,
  projectsError = null,
  detail = null,
  detailLoading = false,
  detailError = null,
  brief = null,
  understandings,
  understandingsLoading = false,
  materials,
  materialsTruncated = false,
  materialsError = null,
  busy = false,
  notice = null,
  onRefresh,
  onSync,
  onToggleBrief,
  onOpenShare,
  onAskAmy,
  onOpenBuild,
  onDraft,
  onAddUnderstanding,
  onConfirmUnderstanding,
  onRejectUnderstanding,
  onVerifyUnderstanding,
  onRetractUnderstanding,
  onSupersedeUnderstanding,
  onDistillUnderstanding,
}: ProjectWorkbenchViewProps) {
  const { t } = useI18n();
  const [filter, setFilter] = useState<ClaimFilter>("all");
  const [draftKind, setDraftKind] = useState<PaUnderstandingKind>("domain_rule");
  const [draftScopeType, setDraftScopeType] =
    useState<PaUnderstandingScopeType>("topic");
  const [draftScopeValue, setDraftScopeValue] = useState("");
  const [draftText, setDraftText] = useState("");
  const [evidenceType, setEvidenceType] = useState<"note" | "file">("note");
  const [evidenceValue, setEvidenceValue] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [supersedingId, setSupersedingId] = useState<string | null>(null);
  const [supersedeText, setSupersedeText] = useState("");
  const [retractConfirmId, setRetractConfirmId] = useState<string | null>(null);

  const counts = useMemo(() => {
    const candidate = understandings.filter((item) => item.status === "candidate").length;
    const stale = understandings.filter((item) => item.status === "active" && item.stale).length;
    const active = understandings.filter((item) => item.status === "active" && !item.stale).length;
    return { active, candidate, stale, total: understandings.length };
  }, [understandings]);

  const filtered = useMemo(
    () =>
      understandings.filter((item) => {
        if (filter === "candidate") return item.status === "candidate";
        if (filter === "active") return item.status === "active" && !item.stale;
        if (filter === "stale") return item.status === "active" && item.stale;
        return true;
      }),
    [filter, understandings],
  );

  const canWrite = detail?.can_write === true;
  const hasDraftable = counts.active > 0;
  const draftPrompt = buildUnderstandingDraftPrompt({
    projectName: detail?.project?.name,
    claims: understandings,
    kindLabel: (kind) =>
      t(
        UNDERSTANDING_KIND_KEY[kind as PaUnderstandingKind] ??
          "pa.understandingKindArchitecture",
      ),
  });
  const briefText =
    brief?.text || detail?.state?.state?.brief || "";
  const canAdd =
    canWrite &&
    Boolean(onAddUnderstanding) &&
    !busy &&
    !submitting &&
    Boolean(draftText.trim()) &&
    Boolean(evidenceValue.trim()) &&
    (draftScopeType === "repo" || Boolean(draftScopeValue.trim()));

  const submitAdd = async () => {
    if (!canAdd || !onAddUnderstanding) return;
    setSubmitting(true);
    try {
      await onAddUnderstanding({
        kind: draftKind,
        text: draftText.trim(),
        scope: {
          type: draftScopeType,
          value: draftScopeType === "repo" ? "repo" : draftScopeValue.trim(),
        },
        evidence: [
          evidenceType === "note"
            ? { type: "note", note: evidenceValue.trim() }
            : { type: "file", path: evidenceValue.trim() },
        ],
      });
      setDraftText("");
      setEvidenceValue("");
      if (draftScopeType !== "repo") setDraftScopeValue("");
    } finally {
      setSubmitting(false);
    }
  };

  const filterButtons: { key: ClaimFilter; labelKey: MsgKey; count: number }[] = [
    { key: "all", labelKey: "projectWorkbench.understandingFilterAll", count: counts.total },
    { key: "active", labelKey: "projectWorkbench.understandingFilterActive", count: counts.active },
    { key: "candidate", labelKey: "projectWorkbench.understandingFilterCandidate", count: counts.candidate },
    { key: "stale", labelKey: "projectWorkbench.understandingFilterStale", count: counts.stale },
  ];

  return (
    <div className="space-y-4" data-testid="project-workbench">
      <PageHeader
        title={t("projectWorkbench.title")}
        description={t("projectWorkbench.desc")}
        actions={
          onRefresh ? (
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              disabled={busy}
              onClick={onRefresh}
            >
              <RefreshIcon className="h-3 w-3" />
              {t("projectWorkbench.refresh")}
            </button>
          ) : undefined
        }
      />
      {notice && (
        <p className="rounded-[--radius-md] border border-accent-border/60 bg-accent-soft px-3 py-2 text-[11px] text-accent-ink">
          {notice}
        </p>
      )}
      <div className="grid gap-4 lg:grid-cols-[270px_minmax(0,1fr)]">
        <aside className="min-w-0 space-y-3">
          <Panel
            title={t("projectWorkbench.projectsTitle")}
            description={t("projectWorkbench.projectsDesc")}
            bodyClass="space-y-2 px-3 py-3"
          >
            {projectsError && <ErrorNotice message={projectsError} />}
            {projectsLoading && (
              <p className="text-[11px] text-ink-subtle">{t("projectWorkbench.projectsLoading")}</p>
            )}
            {!projectsLoading && !projectsError && projects.length === 0 && (
              <p className="text-[11px] leading-relaxed text-ink-subtle">
                {t("projectWorkbench.projectsEmpty")}
              </p>
            )}
            <ul className="space-y-1.5">
              {projects.map((project) => {
                const selected = project.id === selectedId;
                return (
                  <li key={project.id}>
                    <button
                      type="button"
                      aria-current={selected ? "true" : undefined}
                      className={`w-full rounded-[--radius-md] border px-2.5 py-2 text-left transition-ui ${
                        selected
                          ? "border-accent-border bg-accent-soft"
                          : "border-line-subtle bg-surface hover:bg-surface-hover"
                      }`}
                      onClick={() => onSelectProject(project.id)}
                    >
                      <div className="flex items-center gap-1.5">
                        <span className="min-w-0 flex-1 truncate text-[12px] font-medium text-ink">
                          {project.name}
                        </span>
                        {project.state.pending_candidates > 0 && (
                          <span className="rounded-full bg-warning-soft px-1.5 py-0.5 text-[10px] font-medium text-warning tnum">
                            {project.state.pending_candidates}
                          </span>
                        )}
                      </div>
                      {project.state.focus && (
                        <p className="mt-0.5 line-clamp-2 text-[10px] leading-relaxed text-ink-muted">
                          {project.state.focus}
                        </p>
                      )}
                      <p className="mt-1 text-[10px] text-ink-subtle">
                        {t("projectWorkbench.projectSummaryMeta", {
                          decisions: project.state.decisions,
                          constraints: project.state.constraints,
                          loops: project.state.open_loops,
                        })}
                      </p>
                    </button>
                  </li>
                );
              })}
            </ul>
          </Panel>
        </aside>

        <main className="min-w-0 space-y-4">
          {!selectedId ? (
            <Panel bodyClass="px-4 py-8">
              <EmptyState
                icon={SparkIcon}
                title={t("projectWorkbench.selectHint")}
                description={t("projectWorkbench.projectsEmpty")}
              />
            </Panel>
          ) : (
            <>
              {detailError && <ErrorNotice message={detailError} onRetry={onRefresh} />}
              {detailLoading && !detail && (
                <p className="text-[11px] text-ink-subtle">{t("projectWorkbench.detailLoading")}</p>
              )}
              {detail && (
                <section className="rounded-[--radius-lg] border border-line-subtle bg-surface p-3">
                  <div className="flex flex-wrap items-start gap-2">
                    <div className="min-w-0 flex-1">
                      <h2 className="truncate text-[15px] font-semibold text-ink">
                        {detail.project.name}
                      </h2>
                      <p className="mt-0.5 break-all font-mono text-[10px] text-ink-subtle">
                        {detail.project.root_path}
                      </p>
                      <p className="mt-1 text-[10px] text-ink-muted">
                        {t("projectWorkbench.understandingCounts", {
                          total: counts.total,
                          active: counts.active,
                          candidate: counts.candidate,
                          stale: counts.stale,
                        })}
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {onAskAmy && (
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-1 text-[11px]"
                          onClick={onAskAmy}
                        >
                          {t("projectWorkbench.askAmy")}
                        </button>
                      )}
                      {onDraft && (
                        <button
                          type="button"
                          className="a-btn a-btn-primary !py-1 text-[11px]"
                          disabled={!hasDraftable || !draftPrompt}
                          title={hasDraftable ? undefined : t("projectWorkbench.draftEmpty")}
                          onClick={onDraft}
                        >
                          {t("pa.understandingDraft")}
                        </button>
                      )}
                      {onOpenShare && (
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-1 text-[11px]"
                          onClick={onOpenShare}
                        >
                          {t("projectWorkbench.shareSnapshot")}
                        </button>
                      )}
                      {onSync && canWrite && (
                        <button
                          type="button"
                          className="a-btn a-btn-ghost !py-1 text-[11px]"
                          disabled={busy}
                          onClick={onSync}
                        >
                          {t("projectWorkbench.sync")}
                        </button>
                      )}
                    </div>
                  </div>
                </section>
              )}

              <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_280px]">
                <div className="min-w-0 space-y-4">
                  <Panel
                    title={t("projectWorkbench.briefTitle")}
                    description={t("projectWorkbench.briefRevision", {
                      rev: brief?.revision ?? detail?.state?.revision ?? 0,
                    })}
                    actions={
                      onToggleBrief && brief ? (
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-0.5 text-[10px]"
                          disabled={busy}
                          onClick={() => onToggleBrief(!brief.enabled)}
                        >
                          {brief.enabled
                            ? t("projectWorkbench.briefDisable")
                            : t("projectWorkbench.briefEnable")}
                        </button>
                      ) : undefined
                    }
                    bodyClass="px-3 py-3"
                  >
                    {briefText ? (
                      <div className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-[11px] leading-relaxed text-ink">
                        {briefText}
                      </div>
                    ) : (
                      <p className="text-[11px] text-ink-subtle">{t("projectWorkbench.briefEmpty")}</p>
                    )}
                  </Panel>

                  <Panel
                    title={t("projectWorkbench.understandingTitle")}
                    description={t("projectWorkbench.understandingDesc")}
                    actions={
                      onDistillUnderstanding && canWrite ? (
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-0.5 text-[10px]"
                          disabled={busy}
                          onClick={() => void onDistillUnderstanding()}
                        >
                          {t("projectWorkbench.distill")}
                        </button>
                      ) : undefined
                    }
                    bodyClass="space-y-3 px-3 py-3"
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      {filterButtons.map((item) => (
                        <button
                          key={item.key}
                          type="button"
                          className={`rounded-full border px-2 py-0.5 text-[10px] transition-ui ${
                            filter === item.key
                              ? "border-accent-border bg-accent-soft text-accent-ink"
                              : "border-line-subtle bg-surface text-ink-muted hover:bg-surface-hover"
                          }`}
                          onClick={() => setFilter(item.key)}
                        >
                          {t(item.labelKey)} {item.count}
                        </button>
                      ))}
                    </div>

                    {understandingsLoading && (
                      <p className="text-[11px] text-ink-subtle">
                        {t("projectWorkbench.understandingLoading")}
                      </p>
                    )}
                    {!understandingsLoading && filtered.length === 0 && (
                      <p className="text-[11px] text-ink-subtle">
                        {t("projectWorkbench.understandingEmpty")}
                      </p>
                    )}
                    <ul className="space-y-2">
                      {filtered.map((claim) => {
                        const activeFresh = claim.status === "active" && !claim.stale;
                        const sources = evidenceText(claim);
                        return (
                          <li
                            key={claim.id}
                            className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-2"
                          >
                            <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-ink-subtle">
                              <span className="font-medium text-ink-muted">
                                {t(
                                  UNDERSTANDING_KIND_KEY[claim.kind] ??
                                    "pa.understandingKindArchitecture",
                                )}
                              </span>
                              <span>
                                {claim.scope?.type}:{claim.scope?.value}
                              </span>
                              <StatusBadge
                                tone={
                                  claim.status === "candidate" || claim.stale
                                    ? "warning"
                                    : "success"
                                }
                              >
                                {claim.status === "candidate"
                                  ? t("pa.understandingStatusCandidate")
                                  : claim.stale
                                    ? t("pa.understandingStale")
                                    : t("pa.understandingStatusActive")}
                              </StatusBadge>
                              <span>
                                {t(
                                  VERIFICATION_KEY[claim.verification] ??
                                    "pa.understandingVerificationInferred",
                                )}
                              </span>
                            </div>
                            <p className="mt-1 text-[11px] leading-relaxed text-ink">
                              {claim.text}
                            </p>
                            {sources && (
                              <p className="mt-1 break-words text-[10px] text-ink-subtle">
                                {t("projectWorkbench.evidencePrefix", { text: sources })}
                              </p>
                            )}
                            {claim.stale && claim.stale_reason && (
                              <p className="mt-0.5 text-[10px] text-warning">
                                {t("pa.understandingStaleReason", {
                                  reason: claim.stale_reason,
                                })}
                              </p>
                            )}
                            <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                              {claim.status === "candidate" &&
                                onConfirmUnderstanding && (
                                  <button
                                    type="button"
                                    className="a-btn a-btn-primary !py-0.5 text-[10px]"
                                    disabled={busy}
                                    onClick={() => void onConfirmUnderstanding(claim.id)}
                                  >
                                    {t("projectWorkbench.confirm")}
                                  </button>
                                )}
                              {claim.status === "candidate" &&
                                onRejectUnderstanding && (
                                  <button
                                    type="button"
                                    className="a-btn a-btn-ghost !py-0.5 text-[10px]"
                                    disabled={busy}
                                    onClick={() => void onRejectUnderstanding(claim.id)}
                                  >
                                    {t("projectWorkbench.reject")}
                                  </button>
                                )}
                              {claim.status === "active" &&
                                onVerifyUnderstanding && (
                                  <button
                                    type="button"
                                    className="a-btn a-btn-outline !py-0.5 text-[10px]"
                                    disabled={busy}
                                    onClick={() => void onVerifyUnderstanding(claim.id)}
                                  >
                                    {t("projectWorkbench.verify")}
                                  </button>
                                )}
                              {claim.status === "active" &&
                                onSupersedeUnderstanding && (
                                  <button
                                    type="button"
                                    className="a-btn a-btn-outline !py-0.5 text-[10px]"
                                    disabled={busy}
                                    onClick={() => {
                                      setSupersedingId(
                                        supersedingId === claim.id ? null : claim.id,
                                      );
                                      setSupersedeText(claim.text);
                                    }}
                                  >
                                    {t("projectWorkbench.supersede")}
                                  </button>
                                )}
                              {claim.status === "active" &&
                                onRetractUnderstanding && (
                                  <button
                                    type="button"
                                    className="a-btn a-btn-ghost !py-0.5 text-[10px]"
                                    disabled={busy}
                                    onClick={() => {
                                      if (retractConfirmId === claim.id) {
                                        setRetractConfirmId(null);
                                        void onRetractUnderstanding(claim.id);
                                      } else {
                                        setRetractConfirmId(claim.id);
                                      }
                                    }}
                                  >
                                    {retractConfirmId === claim.id
                                      ? t("projectWorkbench.retractConfirm")
                                      : t("projectWorkbench.retract")}
                                  </button>
                                )}
                            </div>
                            {supersedingId === claim.id && onSupersedeUnderstanding && (
                              <div className="mt-2 space-y-1.5">
                                <TextArea
                                  label={t("projectWorkbench.supersedePlaceholder")}
                                  value={supersedeText}
                                  rows={2}
                                  onChange={(e) => setSupersedeText(e.target.value)}
                                />
                                <div className="flex justify-end gap-1.5">
                                  <button
                                    type="button"
                                    className="a-btn a-btn-ghost !py-0.5 text-[10px]"
                                    onClick={() => setSupersedingId(null)}
                                  >
                                    {t("common.cancel")}
                                  </button>
                                  <button
                                    type="button"
                                    className="a-btn a-btn-primary !py-0.5 text-[10px]"
                                    disabled={busy || !supersedeText.trim()}
                                    onClick={async () => {
                                      await onSupersedeUnderstanding(
                                        claim.id,
                                        supersedeText.trim(),
                                      );
                                      setSupersedingId(null);
                                    }}
                                  >
                                    {t("projectWorkbench.supersedeSave")}
                                  </button>
                                </div>
                              </div>
                            )}
                            {activeFresh && !sources && (
                              <p className="mt-1 text-[10px] text-ink-subtle">
                                {t("projectWorkbench.evidenceMissing")}
                              </p>
                            )}
                          </li>
                        );
                      })}
                    </ul>

                    {canWrite && onAddUnderstanding && (
                      <div className="space-y-2 rounded-[--radius-md] border border-line-subtle bg-surface p-2.5">
                        <p className="text-[11px] font-medium text-ink-muted">
                          {t("projectWorkbench.understandingAddTitle")}
                        </p>
                        <div className="grid gap-2 sm:grid-cols-2">
                          <Select
                            label={t("projectWorkbench.understandingKind")}
                            value={draftKind}
                            onChange={(v) => setDraftKind(v as PaUnderstandingKind)}
                            options={KIND_OPTIONS.map((kind) => ({
                              value: kind,
                              label: t(
                                UNDERSTANDING_KIND_KEY[kind] ??
                                  "pa.understandingKindArchitecture",
                              ),
                            }))}
                          />
                          <Select
                            label={t("projectWorkbench.understandingScopeType")}
                            value={draftScopeType}
                            onChange={(v) =>
                              setDraftScopeType(v as PaUnderstandingScopeType)
                            }
                            options={SCOPE_TYPES.map((scopeType) => ({
                              value: scopeType,
                              label: t(SCOPE_TYPE_KEY[scopeType]),
                            }))}
                          />
                        </div>
                        {draftScopeType !== "repo" && (
                          <TextInput
                            label={t("projectWorkbench.understandingScopeValue")}
                            placeholder={t("projectWorkbench.understandingScopePlaceholder")}
                            value={draftScopeValue}
                            maxLength={200}
                            onChange={(e) => setDraftScopeValue(e.target.value)}
                          />
                        )}
                        <TextInput
                          label={t("projectWorkbench.understandingText")}
                          placeholder={t("projectWorkbench.understandingTextPlaceholder")}
                          value={draftText}
                          maxLength={1000}
                          onChange={(e) => setDraftText(e.target.value)}
                        />
                        <div className="grid gap-2 sm:grid-cols-[160px_minmax(0,1fr)]">
                          <Select
                            label={t("projectWorkbench.understandingEvidenceType")}
                            value={evidenceType}
                            onChange={(v) => setEvidenceType(v as "note" | "file")}
                            options={[
                              { value: "note", label: t("projectWorkbench.evidenceNote") },
                              { value: "file", label: t("projectWorkbench.evidenceFile") },
                            ]}
                          />
                          <TextInput
                            label={t("projectWorkbench.understandingEvidenceValue")}
                            placeholder={
                              evidenceType === "note"
                                ? t("projectWorkbench.evidenceNotePlaceholder")
                                : t("projectWorkbench.evidenceFilePlaceholder")
                            }
                            value={evidenceValue}
                            maxLength={200}
                            onChange={(e) => setEvidenceValue(e.target.value)}
                          />
                        </div>
                        <div className="flex justify-end">
                          <button
                            type="button"
                            className="a-btn a-btn-primary !py-0.5 text-[10px]"
                            disabled={!canAdd}
                            onClick={() => void submitAdd()}
                          >
                            {t("projectWorkbench.understandingAdd")}
                          </button>
                        </div>
                      </div>
                    )}
                  </Panel>
                </div>

                <div className="min-w-0 space-y-4">
                  <Panel
                    title={t("projectWorkbench.materialsTitle")}
                    description={t("projectWorkbench.materialsDesc")}
                    bodyClass="space-y-2 px-3 py-3"
                  >
                    {materialsError && <ErrorNotice message={materialsError} />}
                    {materials.length === 0 && !materialsError && (
                      <p className="text-[11px] leading-relaxed text-ink-subtle">
                        {t("projectWorkbench.materialsEmpty")}
                      </p>
                    )}
                    {materials.length > 0 && (
                      <ul className="space-y-1">
                        {materials.map((item) => (
                          <li
                            key={item.path}
                            className="flex items-center gap-2 rounded-[--radius-sm] bg-surface-sunken px-2 py-1 text-[11px]"
                          >
                            <span className="shrink-0 text-[10px] text-ink-subtle">
                              {item.kind === "dir"
                                ? t("projectWorkbench.materialDir")
                                : t("projectWorkbench.materialFile")}
                            </span>
                            <span className="min-w-0 flex-1 truncate text-ink">
                              {item.name}
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                    {materialsTruncated && (
                      <p className="text-[10px] text-ink-subtle">
                        {t("projectWorkbench.materialsTruncated")}
                      </p>
                    )}
                    {onOpenBuild && (
                      <button
                        type="button"
                        className="a-btn a-btn-outline !py-0.5 text-[10px]"
                        onClick={onOpenBuild}
                      >
                        {t("projectWorkbench.openBuild")}
                      </button>
                    )}
                  </Panel>
                </div>
              </div>
            </>
          )}
        </main>
      </div>
    </div>
  );
}

export interface ProjectSnapshotShareDialogProps {
  open: boolean;
  projectName: string;
  activeCount: number;
  granteeTenant: string;
  passphrase: string;
  busy: boolean;
  error: string | null;
  createdContractId: string | null;
  onGranteeTenantChange: (value: string) => void;
  onPassphraseChange: (value: string) => void;
  onShare: () => void;
  onClose: () => void;
}

export function ProjectSnapshotShareDialog({
  open,
  projectName,
  activeCount,
  granteeTenant,
  passphrase,
  busy,
  error,
  createdContractId,
  onGranteeTenantChange,
  onPassphraseChange,
  onShare,
  onClose,
}: ProjectSnapshotShareDialogProps) {
  const { t } = useI18n();
  const canSubmit =
    !busy &&
    Boolean(granteeTenant.trim()) &&
    Boolean(passphrase.trim());
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t("projectWorkbench.shareTitle")}
      description={t("projectWorkbench.shareDesc")}
      footer={
        <div className="flex justify-end gap-2">
          <button
            type="button"
            className="a-btn a-btn-outline !py-1 text-[11px]"
            disabled={busy}
            onClick={onClose}
          >
            {t("projectWorkbench.shareClose")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={!canSubmit}
            onClick={onShare}
          >
            {busy
              ? t("projectWorkbench.shareBusy")
              : createdContractId
                ? t("projectWorkbench.shareRetry")
                : t("projectWorkbench.shareAction")}
          </button>
        </div>
      }
    >
      <div className="space-y-3 text-[11px]">
        <p className="text-ink-muted">
          {t("projectWorkbench.shareSummary", {
            project: projectName,
            n: activeCount,
          })}
        </p>
        <TextInput
          label={t("projectWorkbench.shareGrantee")}
          placeholder={t("projectWorkbench.shareGranteePlaceholder")}
          inputMode="numeric"
          disabled={busy || Boolean(createdContractId)}
          value={granteeTenant}
          onChange={(e) => onGranteeTenantChange(e.target.value)}
        />
        <TextInput
          type="password"
          label={t("projectWorkbench.sharePassphrase")}
          placeholder={t("projectWorkbench.sharePassphrasePlaceholder")}
          disabled={busy || Boolean(createdContractId)}
          value={passphrase}
          onChange={(e) => onPassphraseChange(e.target.value)}
        />
        {createdContractId && (
          <p className="rounded-[--radius-sm] border border-warning-border bg-warning-soft px-2 py-1.5 text-warning">
            {t("projectWorkbench.sharePartial", {
              id: createdContractId.slice(0, 8),
            })}
          </p>
        )}
        {error && (
          <p className="rounded-[--radius-sm] border border-danger-border/60 bg-danger-soft px-2 py-1.5 text-danger">
            {error}
          </p>
        )}
        <p className="text-[10px] leading-relaxed text-ink-subtle">
          {t("projectWorkbench.shareHint")}
        </p>
      </div>
    </Modal>
  );
}

export function ProjectWorkbench() {
  const { t } = useI18n();
  const { toast } = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { activeWorkspaceId, setActiveWorkspaceId } = useWorkspace();
  const [selectedOverride, setSelectedOverride] = useState<string | null>(null);
  const [shareOpen, setShareOpen] = useState(false);
  const [granteeTenant, setGranteeTenant] = useState("");
  const [sharePassphrase, setSharePassphrase] = useState("");
  const [shareBusy, setShareBusy] = useState(false);
  const [shareError, setShareError] = useState<string | null>(null);
  const [createdShareId, setCreatedShareId] = useState<string | null>(null);
  const [pendingShareCiphertext, setPendingShareCiphertext] = useState<string | null>(null);

  const projectsQ = useQuery({
    queryKey: ["pa", "projects"],
    queryFn: () => paAPI.listProjects(),
  });
  const projects = useMemo(() => projectsQ.data?.items ?? [], [projectsQ.data]);
  const selectedId = useMemo(() => {
    const ids = new Set(projects.map((project) => project.id));
    if (selectedOverride && ids.has(selectedOverride)) return selectedOverride;
    if (activeWorkspaceId && ids.has(activeWorkspaceId)) return activeWorkspaceId;
    return projects[0]?.id ?? null;
  }, [activeWorkspaceId, projects, selectedOverride]);

  const detailQ = useQuery({
    queryKey: ["pa", "project", selectedId],
    queryFn: () => paAPI.getProject(selectedId!),
    enabled: Boolean(selectedId),
  });
  const briefQ = useQuery({
    queryKey: ["pa", "project", "brief", selectedId],
    queryFn: () => paAPI.briefPreview(selectedId!),
    enabled: Boolean(selectedId),
  });
  const canWrite = detailQ.data?.can_write === true;
  const understandingsQ = useQuery({
    queryKey: ["pa", "project", "understanding", selectedId, canWrite],
    queryFn: () =>
      paAPI.projectUnderstandings(
        selectedId!,
        canWrite
          ? { include_stale: true, include_candidates: true, limit: 200 }
          : { limit: 200 },
      ),
    enabled: Boolean(selectedId) && detailQ.isSuccess,
  });
  const treeQ = useQuery({
    queryKey: ["build", "workspace-tree", selectedId],
    queryFn: () => buildAPI.workspaceTree(selectedId!),
    enabled: Boolean(selectedId),
    retry: false,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["pa", "projects"] });
    if (!selectedId) return;
    queryClient.invalidateQueries({ queryKey: ["pa", "project", selectedId] });
    queryClient.invalidateQueries({ queryKey: ["pa", "project", "brief", selectedId] });
    queryClient.invalidateQueries({ queryKey: ["pa", "project", "understanding", selectedId] });
  };
  const onError = (err: Error) =>
    toast(t("projectWorkbench.actionFailed", { msg: err.message }), "error");

  const sync = useMutation({
    mutationFn: () => paAPI.syncProject(selectedId!),
    onSuccess: invalidate,
    onError,
  });
  const briefSettings = useMutation({
    mutationFn: (enabled: boolean) => paAPI.setBriefSettings(selectedId!, enabled),
    onSuccess: invalidate,
    onError,
  });
  const addUnderstanding = useMutation({
    mutationFn: (body: PaUnderstandingCreateBody) =>
      paAPI.addProjectUnderstanding(selectedId!, body),
    onSuccess: () => {
      invalidate();
      toast(t("projectWorkbench.understandingAddDone"), "success");
    },
    onError,
  });
  const confirmUnderstanding = useMutation({
    mutationFn: (id: string) => paAPI.confirmProjectUnderstanding(selectedId!, id),
    onSuccess: invalidate,
    onError,
  });
  const rejectUnderstanding = useMutation({
    mutationFn: (id: string) => paAPI.rejectProjectUnderstanding(selectedId!, id),
    onSuccess: invalidate,
    onError,
  });
  const verifyUnderstanding = useMutation({
    mutationFn: (id: string) => paAPI.verifyProjectUnderstanding(selectedId!, id),
    onSuccess: invalidate,
    onError,
  });
  const retractUnderstanding = useMutation({
    mutationFn: (id: string) => paAPI.retractProjectUnderstanding(selectedId!, id),
    onSuccess: invalidate,
    onError,
  });
  const supersedeUnderstanding = useMutation({
    mutationFn: ({ id, text }: { id: string; text: string }) =>
      paAPI.supersedeProjectUnderstanding(selectedId!, id, { text }),
    onSuccess: invalidate,
    onError,
  });
  const distillUnderstanding = useMutation({
    mutationFn: () => paAPI.distillProjectUnderstanding(selectedId!),
    onSuccess: () => {
      invalidate();
      toast(t("pa.understandingDistillQueued"), "success");
    },
    onError,
  });

  const understandingItems = useMemo(
    () => understandingsQ.data?.items ?? [],
    [understandingsQ.data],
  );
  const draftPrompt = buildUnderstandingDraftPrompt({
    projectName: detailQ.data?.project?.name,
    claims: understandingItems,
    kindLabel: (kind) =>
      t(
        UNDERSTANDING_KIND_KEY[kind as PaUnderstandingKind] ??
          "pa.understandingKindArchitecture",
      ),
  });
  const treeChildren: BuildTreeNode[] = treeQ.data?.children ?? [];
  const materials: WorkbenchMaterial[] = treeChildren.slice(0, 12).map((node) => ({
    name: node.name,
    path: node.path,
    kind: node.kind,
  }));
  const materialsTruncated = Boolean(
    treeQ.data?.truncated || treeChildren.length > 12,
  );
  const busy =
    sync.isPending ||
    briefSettings.isPending ||
    addUnderstanding.isPending ||
    confirmUnderstanding.isPending ||
    rejectUnderstanding.isPending ||
    verifyUnderstanding.isPending ||
    retractUnderstanding.isPending ||
    supersedeUnderstanding.isPending ||
    distillUnderstanding.isPending ||
    shareBusy;

  const notice = sync.data
    ? t("projectWorkbench.synced", { n: sync.data.queued?.length ?? 0 })
    : null;

  const selectProject = (id: string) => {
    setSelectedOverride(id);
    setActiveWorkspaceId(id);
    setShareOpen(false);
    setShareError(null);
  };

  const closeShare = () => {
    if (shareBusy) return;
    setShareOpen(false);
    setShareError(null);
    setCreatedShareId(null);
    setPendingShareCiphertext(null);
  };

  const shareSnapshot = async () => {
    if (!selectedId || !detailQ.data) return;
    const tenant = Number(granteeTenant.trim());
    if (!Number.isInteger(tenant) || tenant <= 0) {
      setShareError(t("projectWorkbench.shareInvalidTenant"));
      return;
    }
    const secret = sharePassphrase.trim();
    if (!secret) {
      setShareError(t("projectWorkbench.sharePassphraseRequired"));
      return;
    }
    setShareBusy(true);
    setShareError(null);
    let contractId = createdShareId;
    try {
      let ciphertext = pendingShareCiphertext;
      if (!contractId) {
        const snapshot = buildProjectSnapshot({
          projectName: detailQ.data.project.name,
          projectSlug: detailQ.data.project.slug,
          brief: briefQ.data?.text || detailQ.data.state.state.brief || "",
          claims: understandingItems,
          state: detailQ.data.state.state,
        });
        const encrypted = await encryptSharePayload(snapshot, secret);
        const created = await shareAPI.create({
          grantee_tenant_id: tenant,
          resource_type: "project",
          resource_id: selectedId,
          mode: "e2ee_space",
          scopes: ["read"],
          wrapped_key: encrypted.wrappedKey,
        });
        contractId = created.id;
        ciphertext = encrypted.ciphertext;
        setCreatedShareId(contractId);
        setPendingShareCiphertext(ciphertext);
      }
      if (!ciphertext) throw new Error(t("projectWorkbench.shareEmptyCiphertext"));
      await shareAPI.uploadCiphertext(contractId, ciphertext);
      queryClient.invalidateQueries({ queryKey: ["share", "contracts"] });
      toast(t("projectWorkbench.shareDone", { id: contractId.slice(0, 8) }), "success");
      setShareOpen(false);
      setGranteeTenant("");
      setSharePassphrase("");
      setCreatedShareId(null);
      setPendingShareCiphertext(null);
    } catch (err) {
      const message = err instanceof Error ? err.message : "error";
      setShareError(message);
      if (contractId) {
        toast(t("projectWorkbench.sharePartial", { id: contractId.slice(0, 8) }), "error");
      }
    } finally {
      setShareBusy(false);
    }
  };

  return (
    <>
      <ProjectWorkbenchView
        projects={projects}
        selectedId={selectedId}
        onSelectProject={selectProject}
        projectsLoading={projectsQ.isLoading}
        projectsError={projectsQ.error ? (projectsQ.error as Error).message : null}
        detail={detailQ.data ?? null}
        detailLoading={detailQ.isLoading}
        detailError={detailQ.error ? (detailQ.error as Error).message : null}
        brief={briefQ.data ?? null}
        understandings={understandingItems}
        understandingsLoading={understandingsQ.isLoading}
        materials={materials}
        materialsTruncated={materialsTruncated}
        materialsError={treeQ.isError ? (treeQ.error as Error).message : null}
        busy={busy}
        notice={notice}
        onRefresh={() => {
          void projectsQ.refetch();
          if (selectedId) {
            void detailQ.refetch();
            void briefQ.refetch();
            void understandingsQ.refetch();
            void treeQ.refetch();
          }
        }}
        onSync={() => sync.mutate()}
        onToggleBrief={(enabled) => briefSettings.mutate(enabled)}
        onOpenShare={
          selectedId && detailQ.data
            ? () => {
                setShareError(null);
                setCreatedShareId(null);
                setPendingShareCiphertext(null);
                setShareOpen(true);
              }
            : undefined
        }
        onAskAmy={
          selectedId
            ? () =>
                navigate(
                  `/amy?workspace=${encodeURIComponent(selectedId)}&thread=new`,
                )
            : undefined
        }
        onDraft={
          selectedId && draftPrompt
            ? () =>
                navigate(
                  `/amy?workspace=${encodeURIComponent(selectedId)}&thread=new&draft=${encodeURIComponent(draftPrompt)}`,
                )
            : undefined
        }
        onOpenBuild={
          selectedId
            ? () => {
                setActiveWorkspaceId(selectedId);
                navigate("/build");
              }
            : undefined
        }
        onAddUnderstanding={
          canWrite
            ? async (body) => {
                await addUnderstanding.mutateAsync(body);
              }
            : undefined
        }
        onConfirmUnderstanding={
          canWrite
            ? async (id) => {
                await confirmUnderstanding.mutateAsync(id);
              }
            : undefined
        }
        onRejectUnderstanding={
          canWrite
            ? async (id) => {
                await rejectUnderstanding.mutateAsync(id);
              }
            : undefined
        }
        onVerifyUnderstanding={
          canWrite
            ? async (id) => {
                await verifyUnderstanding.mutateAsync(id);
              }
            : undefined
        }
        onRetractUnderstanding={
          canWrite
            ? async (id) => {
                await retractUnderstanding.mutateAsync(id);
              }
            : undefined
        }
        onSupersedeUnderstanding={
          canWrite
            ? async (id, text) => {
                await supersedeUnderstanding.mutateAsync({ id, text });
              }
            : undefined
        }
        onDistillUnderstanding={
          canWrite
            ? async () => {
                await distillUnderstanding.mutateAsync();
              }
            : undefined
        }
      />
      {detailQ.data && (
        <ProjectSnapshotShareDialog
          open={shareOpen}
          projectName={detailQ.data.project.name}
          activeCount={understandingItems.filter((item) => item.status === "active" && !item.stale).length}
          granteeTenant={granteeTenant}
          passphrase={sharePassphrase}
          busy={shareBusy}
          error={shareError}
          createdContractId={createdShareId}
          onGranteeTenantChange={setGranteeTenant}
          onPassphraseChange={setSharePassphrase}
          onShare={() => void shareSnapshot()}
          onClose={closeShare}
        />
      )}
    </>
  );
}
