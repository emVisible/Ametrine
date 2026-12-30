import { useState } from "react";
import { Link } from "react-router";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  personalAPI,
  type MemoryCard,
  type MemoryConflict,
} from "../../api/personal";
import { CompanionAvatar } from "./CompanionAvatar";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import {
  EmptyState,
  ErrorState,
  Loading,
  Modal,
  Panel,
  SearchInput,
  Select,
  StatusBadge,
  Tabs,
  TextArea,
} from "../ui";
import { ClockIcon, PinIcon, PlusIcon, SettingsIcon } from "../icons";

type ActionVars = { kind: string; id: string; text?: string; companion?: string };
type MemoryView = "all" | "review" | "timeline";
type TFunction = (key: MsgKey, vars?: Record<string, string | number>) => string;
type BadgeTone = "neutral" | "accent" | "success" | "warning" | "danger";

const PAGE_SIZE = 40;

const MEMORY_TYPE_ORDER = [
  "profile",
  "preference",
  "fact",
  "decision",
  "commitment",
  "lesson",
  "pattern",
  "relationship",
  "episode",
  "boundary",
  "ritual",
  "promise",
] as const;

const MEMORY_TYPE_KEYS: Record<string, MsgKey> = {
  profile: "memoryHome.typeProfile",
  preference: "memoryHome.typePreference",
  fact: "memoryHome.typeFact",
  decision: "memoryHome.typeDecision",
  commitment: "memoryHome.typeCommitment",
  lesson: "memoryHome.typeLesson",
  pattern: "memoryHome.typePattern",
  relationship: "memoryHome.typeRelationship",
  episode: "memoryHome.typeEpisode",
  boundary: "memoryHome.typeBoundary",
  ritual: "memoryHome.typeRitual",
  promise: "memoryHome.typePromise",
};

const STATUS_ORDER = [
  "active",
  "candidate",
  "contested",
  "archived",
  "withheld",
  "retracted",
  "rejected",
  "expired",
  "superseded",
] as const;

const STATUS_KEYS: Record<string, MsgKey> = {
  active: "memoryHome.filterActive",
  candidate: "memoryHome.filterCandidate",
  contested: "memoryHome.statusContested",
  superseded: "memoryHome.statusSuperseded",
  archived: "memoryHome.filterArchived",
  expired: "memoryHome.statusExpired",
  withheld: "memoryHome.filterWithheld",
  retracted: "memoryHome.filterRetracted",
  rejected: "memoryHome.statusRejected",
};

const STATUS_TONE: Record<string, BadgeTone> = {
  candidate: "warning",
  contested: "warning",
  rejected: "danger",
  retracted: "danger",
};

function memoryTypeLabel(t: TFunction, type: string): string {
  const key = MEMORY_TYPE_KEYS[type];
  return key ? t(key) : type;
}

function memoryTypeToneClass(type: string): string {
  if (
    ["profile", "preference", "boundary", "relationship", "decision", "ritual"].includes(
      type,
    )
  ) {
    return "border-accent-border bg-accent-soft text-accent-ink";
  }
  if (["promise", "commitment"].includes(type)) {
    return "border-success-border bg-success-soft text-success";
  }
  if (["lesson", "pattern"].includes(type)) {
    return "border-line bg-surface-sunken text-ink-muted";
  }
  return "border-line-subtle bg-surface-sunken text-ink-subtle";
}

function statusLabel(t: TFunction, status: string): string {
  const key = STATUS_KEYS[status];
  return key ? t(key) : status;
}

function statusTone(status: string): BadgeTone {
  return STATUS_TONE[status] ?? "neutral";
}

function parseDate(value?: string | null): Date | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

function formatDay(value?: string | null): string {
  const date = parseDate(value);
  if (!date) return value ? value.slice(0, 10) : "";
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

function formatDateTime(value?: string | null): string {
  const date = parseDate(value);
  if (!date) return value ? value.slice(0, 16).replace("T", " ") : "";
  return `${formatDay(value)} ${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

function resolveSpaceLabel(
  space: string,
  companionOptions: Array<{ id: string; name: string; space: string }>,
  t: TFunction,
): string {
  if (space === "user_core") return t("memoryHome.spaceUserCore");
  if (space.startsWith("relationship:")) {
    const id = space.slice("relationship:".length);
    const name =
      companionOptions.find((companion) => companion.id === id || companion.space === space)
        ?.name || id;
    return `${t("memoryHome.spaceRelationship")} · ${name}`;
  }
  return space;
}

function MemoryTypeBadge({ type }: { type: string }) {
  const { t } = useI18n();
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium leading-none ${memoryTypeToneClass(type)}`}
    >
      {memoryTypeLabel(t, type)}
    </span>
  );
}

export function MemoryRow({
  item,
  mutation,
  editing,
  editText,
  spaceLabel,
  onEdit,
  onEditText,
  onSave,
  onCancel,
}: {
  item: MemoryCard;
  mutation: { mutate: (body: ActionVars) => void; isPending: boolean };
  editing: boolean;
  editText: string;
  spaceLabel: string;
  onEdit: () => void;
  onEditText: (value: string) => void;
  onSave: () => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const [moreOpen, setMoreOpen] = useState(false);
  const isCandidate = item.status === "candidate";
  const isActive = item.status === "active";
  const isWithheld = item.status === "withheld";
  const isArchived = item.status === "archived";
  const isRetracted = item.status === "retracted";
  const isUntrusted = Boolean(item.tainted) || item.trust_level === "untrusted";
  const isCaution = !isUntrusted && item.trust_level === "caution";
  const busy = mutation.isPending;
  const deadline = isCandidate ? item.auto_accept_at : null;
  const actionClass =
    "rounded-md px-1.5 py-0.5 text-[11px] text-ink-subtle transition-ui hover:bg-surface-hover hover:text-ink disabled:cursor-not-allowed disabled:opacity-50";
  const dangerClass = `${actionClass} hover:bg-danger-soft hover:text-danger`;
  const confirmForget = () => {
    if (window.confirm(t("memoryHome.forgetConfirm"))) {
      mutation.mutate({ kind: "forget", id: item.id });
    }
  };

  return (
    <li className="px-4 py-3.5 transition-colors hover:bg-surface-sunken/35">
      <div className="flex flex-wrap items-center gap-1.5">
        <MemoryTypeBadge type={item.memory_type} />
        <span className="text-[10px] text-ink-subtle">{spaceLabel}</span>
        {isUntrusted && (
          <StatusBadge tone="danger">{t("memoryHome.trustUntrusted")}</StatusBadge>
        )}
        {isCaution && (
          <StatusBadge tone="warning">{t("memoryHome.trustCaution")}</StatusBadge>
        )}
        {item.status !== "active" && (
          <StatusBadge tone={statusTone(item.status)} dot>
            {statusLabel(t, item.status)}
          </StatusBadge>
        )}
        {item.pinned && (
          <span className="inline-flex items-center gap-1 text-[10px] font-medium text-accent-ink">
            <PinIcon className="h-3 w-3" aria-hidden />
            {t("memoryHome.pinned")}
          </span>
        )}
        {item.valid_until && (
          <span className="text-[10px] text-ink-subtle">
            {t("memoryHome.validUntil", { at: formatDay(item.valid_until) })}
          </span>
        )}
        {formatDay(item.updated_at || item.created_at) && (
          <span
            className="ml-auto shrink-0 text-[10px] text-ink-subtle tnum"
            title={t("memoryHome.updatedAt", {
              at: formatDateTime(item.updated_at || item.created_at),
            })}
          >
            {formatDay(item.updated_at || item.created_at)}
          </span>
        )}
      </div>
      {isCandidate && (
        <p className="mt-1.5 text-[11px] text-ink-subtle">
          {deadline ? (
            <span className="inline-flex items-center gap-1">
              <ClockIcon className="h-3 w-3" aria-hidden />
              {t("memoryHome.autoAcceptAt", { at: formatDateTime(deadline) })}
            </span>
          ) : (
            <span className="font-medium text-warning">{t("memoryHome.needsReview")}</span>
          )}
        </p>
      )}
      {editing ? (
        <div className="mt-2 space-y-2">
          <TextArea
            value={editText}
            onChange={(event) => onEditText(event.target.value)}
            rows={3}
            autoFocus
          />
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              className="a-btn a-btn-primary !px-2.5 !py-1 text-[11px]"
              onClick={onSave}
              disabled={busy || !editText.trim()}
            >
              {isCandidate ? t("memoryHome.saveAccept") : t("memoryHome.save")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-ghost !px-2.5 !py-1 text-[11px]"
              onClick={onCancel}
            >
              {t("memoryHome.cancel")}
            </button>
          </div>
        </div>
      ) : (
        <p className="mt-1.5 whitespace-pre-wrap text-[--text-sm] leading-relaxed text-ink">
          {item.text}
        </p>
      )}
      {item.evidence?.length ? (
        <details className="mt-2 rounded-[--radius-md] bg-surface-sunken/50 px-2.5 py-1.5 text-[11px] text-ink-subtle">
          <summary className="cursor-pointer select-none hover:text-ink-muted">
            {t("memoryHome.evidence")} · {item.evidence.length}
          </summary>
          <ul className="mt-1.5 space-y-1">
            {item.evidence.slice(0, 5).map((evidence, index) => (
              <li
                key={`${evidence.source_id}-${index}`}
                className="break-words rounded bg-surface px-2 py-1.5 text-[10px] leading-relaxed"
              >
                <span className="font-mono text-ink-subtle">
                  {evidence.source_kind}:{evidence.source_id}
                </span>
                {evidence.quote ? (
                  <span className="text-ink-muted"> · {evidence.quote.slice(0, 220)}</span>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {!editing && (
        <div className="mt-2.5 flex flex-wrap items-center gap-1">
          {isCandidate && (
            <>
              <button
                type="button"
                className="a-btn a-btn-primary !px-2.5 !py-1 text-[11px]"
                disabled={busy}
                onClick={() => mutation.mutate({ kind: "accept", id: item.id })}
              >
                {t("memoryHome.accept")}
              </button>
              <button type="button" className={actionClass} onClick={onEdit}>
                {t("memoryHome.edit")}
              </button>
              <button
                type="button"
                className={actionClass}
                disabled={busy}
                onClick={() => mutation.mutate({ kind: "reject", id: item.id })}
              >
                {t("memoryHome.reject")}
              </button>
            </>
          )}
          {isActive && (
            <>
              <button type="button" className={actionClass} onClick={onEdit}>
                {t("memoryHome.edit")}
              </button>
              <button
                type="button"
                className={actionClass}
                disabled={busy}
                onClick={() => mutation.mutate({ kind: "helpful", id: item.id })}
              >
                {t("memoryHome.helpful")}
              </button>
              <button
                type="button"
                className={actionClass}
                disabled={busy}
                onClick={() => mutation.mutate({ kind: "wrong", id: item.id })}
              >
                {t("memoryHome.wrong")}
              </button>
              <button
                type="button"
                className={actionClass}
                aria-expanded={moreOpen}
                onClick={() => setMoreOpen((open) => !open)}
              >
                {moreOpen ? t("memoryHome.less") : t("memoryHome.more")}
              </button>
              {moreOpen && (
                <>
                  <button
                    type="button"
                    className={actionClass}
                    disabled={busy}
                    onClick={() => mutation.mutate({ kind: "withhold", id: item.id })}
                  >
                    {t("memoryHome.withdraw")}
                  </button>
                  <button type="button" className={dangerClass} disabled={busy} onClick={confirmForget}>
                    {t("memoryHome.forget")}
                  </button>
                </>
              )}
            </>
          )}
          {isWithheld && (
            <>
              <button
                type="button"
                className={actionClass}
                disabled={busy}
                onClick={() => mutation.mutate({ kind: "restore", id: item.id })}
              >
                {t("memoryHome.restore")}
              </button>
              <button type="button" className={dangerClass} disabled={busy} onClick={confirmForget}>
                {t("memoryHome.forget")}
              </button>
            </>
          )}
          {isArchived && (
            <>
              <button
                type="button"
                className={actionClass}
                disabled={busy}
                onClick={() => mutation.mutate({ kind: "restore_archived", id: item.id })}
              >
                {t("memoryHome.restore")}
              </button>
              <button type="button" className={dangerClass} disabled={busy} onClick={confirmForget}>
                {t("memoryHome.forget")}
              </button>
            </>
          )}
          {isRetracted && (
            <button
              type="button"
              className={dangerClass}
              disabled={busy}
              onClick={() => {
                if (window.confirm(t("memoryHome.eraseConfirm"))) {
                  mutation.mutate({ kind: "erase", id: item.id });
                }
              }}
            >
              {t("memoryHome.erase")}
            </button>
          )}
          {!isCandidate && !isActive && !isWithheld && !isArchived && !isRetracted && (
            <button type="button" className={dangerClass} disabled={busy} onClick={confirmForget}>
              {t("memoryHome.forget")}
            </button>
          )}
        </div>
      )}
    </li>
  );
}

export function ConflictCard({
  conflict,
  resolve,
  spaceLabel,
}: {
  conflict: MemoryConflict;
  resolve: { mutate: (body: { id: string; action: string }) => void; isPending: boolean };
  spaceLabel: (space: string) => string;
}) {
  const { t } = useI18n();
  return (
    <div className="overflow-hidden rounded-[--radius-lg] border border-line-subtle bg-surface">
      <ul className="divide-y divide-line-subtle">
        {conflict.items.map((item) => (
          <li key={item.id} className="px-3 py-2.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <MemoryTypeBadge type={item.memory_type} />
              <span className="text-[10px] text-ink-subtle">{spaceLabel(item.space)}</span>
              <span className="ml-auto text-[10px] text-ink-subtle tnum">
                {formatDay(item.updated_at || item.created_at)}
              </span>
            </div>
            <p className="mt-1 whitespace-pre-wrap text-[--text-sm] leading-relaxed text-ink">
              {item.text}
            </p>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-line-subtle bg-surface-sunken/40 px-3 py-2">
        <button
          type="button"
          className="a-btn a-btn-outline !px-2 !py-1 text-[11px]"
          disabled={resolve.isPending}
          onClick={() => resolve.mutate({ id: conflict.id, action: "keep_new" })}
        >
          {t("memoryHome.conflictKeepNew")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-outline !px-2 !py-1 text-[11px]"
          disabled={resolve.isPending}
          onClick={() => resolve.mutate({ id: conflict.id, action: "keep_old" })}
        >
          {t("memoryHome.conflictKeepOld")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-ghost !px-2 !py-1 text-[11px]"
          disabled={resolve.isPending}
          onClick={() => resolve.mutate({ id: conflict.id, action: "keep_both" })}
        >
          {t("memoryHome.conflictKeepBoth")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-ghost !px-2 !py-1 text-[11px] text-danger"
          disabled={resolve.isPending}
          onClick={() => resolve.mutate({ id: conflict.id, action: "reject_all" })}
        >
          {t("memoryHome.conflictRejectAll")}
        </button>
      </div>
    </div>
  );
}

export function MemoryHome() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [view, setView] = useState<MemoryView>("all");
  const [q, setQ] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [spaceFilter, setSpaceFilter] = useState("all");
  const [typeFilter, setTypeFilter] = useState("all");
  const [selectedCompanion, setSelectedCompanion] = useState("amy");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [newText, setNewText] = useState("");
  const [addOpen, setAddOpen] = useState(false);

  const companionsQuery = useQuery({
    queryKey: ["personal", "memory-home", "companions"],
    queryFn: () => personalAPI.companions(),
    staleTime: 30_000,
  });
  const companions = companionsQuery.data?.items ?? [];
  const companionOptions =
    companions.length > 0
      ? companions
      : [
          {
            id: "amy",
            name: "Amy",
            tagline: "",
            color: "rose",
            space: "relationship:amy",
            is_default: true,
            archived: false,
          },
        ];
  const activeCompanions = companionOptions.filter(
    (companion) => !companion.archived || companion.id === selectedCompanion,
  );
  const selectedCompanionName =
    companionOptions.find((companion) => companion.id === selectedCompanion)?.name ||
    selectedCompanion;
  const spaceLabel = (space: string) => resolveSpaceLabel(space, companionOptions, t);

  const digest = useQuery({
    queryKey: ["personal", "memory-home", "digest", selectedCompanion],
    queryFn: () => personalAPI.memoryDigest(selectedCompanion),
    staleTime: 15_000,
  });
  const timelineQuery = useQuery({
    queryKey: ["personal", "memory-home", "timeline", selectedCompanion],
    queryFn: () =>
      personalAPI.memoryTimeline({ space: `relationship:${selectedCompanion}`, limit: 100 }),
    staleTime: 15_000,
  });
  const itemsQuery = useInfiniteQuery({
    queryKey: ["personal", "memory-home", "items", q, statusFilter, spaceFilter, typeFilter],
    queryFn: ({ pageParam }) =>
      personalAPI.memoryItems({
        q: q.trim(),
        status: statusFilter === "all" ? undefined : statusFilter,
        space: spaceFilter === "all" ? undefined : spaceFilter,
        memory_type: typeFilter === "all" ? undefined : typeFilter,
        limit: PAGE_SIZE,
        offset: pageParam,
      }),
    initialPageParam: 0,
    getNextPageParam: (lastPage, allPages) => {
      const loaded = allPages.reduce((sum, page) => sum + page.items.length, 0);
      return loaded < lastPage.total ? loaded : undefined;
    },
  });
  const candidatesQuery = useQuery({
    queryKey: ["personal", "memory-home", "candidates"],
    queryFn: () => personalAPI.memoryItems({ status: "candidate", limit: 100 }),
  });
  const conflictsQuery = useQuery({
    queryKey: ["personal", "memory-home", "conflicts"],
    queryFn: () => personalAPI.memoryConflicts(),
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["personal", "memory-home"] });
    queryClient.invalidateQueries({ queryKey: ["personal", "memory"] });
  };
  const action = useMutation({
    mutationFn: async (body: ActionVars) => {
      switch (body.kind) {
        case "accept":
          return personalAPI.acceptMemoryCandidate(body.id, body.text);
        case "reject":
          return personalAPI.rejectMemoryCandidate(body.id);
        case "helpful":
          return personalAPI.memoryFeedback(body.id, "helpful");
        case "wrong":
          return personalAPI.memoryFeedback(body.id, "wrong");
        case "withhold":
          return personalAPI.withholdMemory(body.id);
        case "restore":
          return personalAPI.restoreWithheldMemory(body.id);
        case "restore_archived":
          return personalAPI.restoreArchivedMemory(body.id);
        case "forget":
          return personalAPI.forgetMemory(body.id);
        case "erase":
          return personalAPI.eraseMemory(body.id);
        case "edit":
          return personalAPI.updateMemory(body.id, { text: body.text });
        case "add":
          return personalAPI.rememberMemory({
            text: body.text || "",
            companion: body.companion || selectedCompanion,
          });
        default:
          return null;
      }
    },
    onSuccess: (_result, body) => {
      if (body.kind === "add") {
        setNewText("");
        setAddOpen(false);
        toast(t("memoryHome.added"), "success");
      } else if (body.kind === "edit" || body.kind === "accept") {
        setEditingId(null);
      } else if (body.kind === "erase") {
        toast(t("memoryHome.erased"), "success");
      }
      invalidate();
    },
    onError: (error: Error) => toast(t("memoryHome.actionFailed", { msg: error.message }), "error"),
  });
  const resolve = useMutation({
    mutationFn: (body: { id: string; action: string }) =>
      personalAPI.resolveMemoryConflict(body.id, body.action),
    onSuccess: invalidate,
    onError: (error: Error) => toast(t("memoryHome.actionFailed", { msg: error.message }), "error"),
  });

  const items = itemsQuery.data?.pages.flatMap((page) => page.items) ?? [];
  const total = itemsQuery.data?.pages[0]?.total ?? 0;
  const candidates = candidatesQuery.data?.items ?? [];
  const conflicts = conflictsQuery.data?.conflicts ?? [];
  const timelineItems = timelineQuery.data?.items ?? [];
  const reviewCount = candidates.length + conflicts.length;
  const filtersActive = Boolean(
    q.trim() || statusFilter !== "all" || spaceFilter !== "all" || typeFilter !== "all",
  );
  const resetFilters = () => {
    setQ("");
    setStatusFilter("all");
    setSpaceFilter("all");
    setTypeFilter("all");
  };
  const timelineDate = (item: MemoryCard) =>
    (item.observed_at || item.valid_from || item.created_at || "").slice(0, 10);

  const renderMemoryRow = (item: MemoryCard) => (
    <MemoryRow
      key={item.id}
      item={item}
      mutation={action}
      editing={editingId === item.id}
      editText={editText}
      spaceLabel={spaceLabel(item.space)}
      onEdit={() => {
        setEditingId(item.id);
        setEditText(item.text);
      }}
      onEditText={setEditText}
      onSave={() => {
        if (item.status === "candidate") {
          action.mutate({ kind: "accept", id: item.id, text: editText });
        } else {
          action.mutate({ kind: "edit", id: item.id, text: editText });
        }
      }}
      onCancel={() => setEditingId(null)}
    />
  );

  const statusOptions = [
    { value: "all", label: t("memoryHome.filterStatusAll") },
    ...STATUS_ORDER.map((status) => ({ value: status, label: statusLabel(t, status) })),
  ];
  const spaceOptions = [
    { value: "all", label: t("memoryHome.filterSpaceAll") },
    { value: "user_core", label: t("memoryHome.spaceUserCore") },
    ...companionOptions.map((companion) => ({
      value: companion.space,
      label: `${t("memoryHome.spaceRelationship")} · ${companion.name}`,
    })),
  ];
  const typeOptions = [
    { value: "all", label: t("memoryHome.filterTypeAll") },
    ...MEMORY_TYPE_ORDER.map((type) => ({ value: type, label: memoryTypeLabel(t, type) })),
  ];

  const selectCompanion = (id: string) => {
    setSelectedCompanion(id);
    if (spaceFilter === "all" || spaceFilter.startsWith("relationship:")) {
      setSpaceFilter(`relationship:${id}`);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 rounded-[--radius-xl] border border-line-subtle bg-surface px-3 py-2.5 shadow-card">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
          {activeCompanions.map((companion) => {
            const selected = companion.id === selectedCompanion;
            return (
              <button
                key={companion.id}
                type="button"
                aria-pressed={selected}
                onClick={() => selectCompanion(companion.id)}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] transition-ui ${
                  selected
                    ? "border-accent-border bg-accent-soft font-medium text-accent-ink"
                    : "border-line-subtle bg-surface text-ink-muted hover:border-line-strong hover:bg-surface-hover hover:text-ink"
                }`}
              >
                <CompanionAvatar
                  companion={companion}
                  size="xs"
                  ringClassName={selected ? "ring-accent-border" : "ring-line-subtle"}
                />
                <span className="max-w-[8rem] truncate">{companion.name}</span>
              </button>
            );
          })}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <Link
            to="/amy?tab=system&section=memory"
            className="a-btn a-btn-ghost !px-2 !py-1 text-[11px]"
          >
            <SettingsIcon className="h-3.5 w-3.5" />
            {t("memoryHome.manageCompanions")}
          </Link>
          <button
            type="button"
            className="a-btn a-btn-primary !px-3 !py-1.5 text-[12px]"
            onClick={() => setAddOpen(true)}
          >
            <PlusIcon className="h-3.5 w-3.5" />
            {t("memoryHome.quickAdd")}
          </button>
        </div>
      </div>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="min-w-0 space-y-4">
          <Tabs
            value={view}
            onChange={setView}
            ariaLabel={t("memoryHome.viewsAria")}
            className="mb-0"
            items={[
              { key: "all", label: t("memoryHome.viewAll") },
              {
                key: "review",
                label: t("memoryHome.viewReview"),
                badge: reviewCount || undefined,
              },
              { key: "timeline", label: t("memoryHome.viewTimeline") },
            ]}
          />

          {view === "all" && (
            <Panel
              title={t("memoryHome.allTitle")}
              description={t("memoryHome.allDesc")}
              actions={
                itemsQuery.data ? (
                  <span className="rounded-full bg-surface px-2 py-0.5 text-[10px] font-medium text-ink-subtle ring-1 ring-line-subtle tnum">
                    {t("memoryHome.memoryCount", { n: total })}
                  </span>
                ) : undefined
              }
            >
              <div className="border-b border-line-subtle bg-surface-sunken/45 px-4 py-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <SearchInput
                    value={q}
                    onValueChange={setQ}
                    placeholder={t("memoryHome.searchPlaceholder")}
                    className="min-w-[12rem] flex-1"
                  />
                  <Select
                    aria-label={t("memoryHome.statusLabel")}
                    value={statusFilter}
                    onChange={(value) => setStatusFilter(String(value))}
                    className="!w-auto min-w-[6.5rem]"
                    options={statusOptions}
                  />
                  <Select
                    aria-label={t("memoryHome.spaceLabel")}
                    value={spaceFilter}
                    onChange={(value) => setSpaceFilter(String(value))}
                    className="!w-auto min-w-[6.5rem]"
                    options={spaceOptions}
                  />
                  <Select
                    aria-label={t("memoryHome.typeLabel")}
                    value={typeFilter}
                    onChange={(value) => setTypeFilter(String(value))}
                    className="!w-auto min-w-[6.5rem]"
                    options={typeOptions}
                  />
                  {filtersActive && (
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-2 !py-1 text-[11px]"
                      onClick={resetFilters}
                    >
                      {t("memoryHome.resetFilters")}
                    </button>
                  )}
                </div>
              </div>
              {itemsQuery.isLoading ? (
                <Loading />
              ) : itemsQuery.isError ? (
                <ErrorState
                  error={itemsQuery.error}
                  onRetry={() => void itemsQuery.refetch()}
                />
              ) : items.length ? (
                <>
                  <ul className="divide-y divide-line-subtle">
                    {items.map(renderMemoryRow)}
                  </ul>
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line-subtle px-4 py-2.5 text-[11px] text-ink-subtle">
                    <span className="tnum">
                      {t("memoryHome.shownCount", { shown: items.length, total })}
                    </span>
                    {itemsQuery.hasNextPage && (
                      <button
                        type="button"
                        className="a-btn a-btn-outline !px-2.5 !py-1 text-[11px]"
                        disabled={itemsQuery.isFetchingNextPage}
                        onClick={() => void itemsQuery.fetchNextPage()}
                      >
                        {itemsQuery.isFetchingNextPage
                          ? t("memoryHome.loadingMore")
                          : t("memoryHome.loadMore")}
                      </button>
                    )}
                  </div>
                </>
              ) : (
                <EmptyState
                  title={filtersActive ? t("memoryHome.noMatch") : t("memoryHome.empty")}
                  description={filtersActive ? t("memoryHome.noMatchHint") : undefined}
                  action={
                    filtersActive ? (
                      <button
                        type="button"
                        className="a-btn a-btn-outline !py-1"
                        onClick={resetFilters}
                      >
                        {t("memoryHome.resetFilters")}
                      </button>
                    ) : undefined
                  }
                />
              )}
            </Panel>
          )}

          {view === "review" && (
            candidatesQuery.isLoading || conflictsQuery.isLoading ? (
              <Panel>
                <Loading />
              </Panel>
            ) : candidates.length === 0 &&
              conflicts.length === 0 &&
              !candidatesQuery.isError &&
              !conflictsQuery.isError ? (
              <Panel>
                <EmptyState title={t("memoryHome.reviewEmpty")} />
              </Panel>
            ) : (
              <div className="space-y-4">
                {(candidates.length > 0 || candidatesQuery.isError) && (
                  <Panel
                    title={t("memoryHome.pendingTitle")}
                    description={t("memoryHome.pendingDesc")}
                    actions={
                      candidates.length ? (
                        <StatusBadge tone="warning">{candidates.length}</StatusBadge>
                      ) : undefined
                    }
                  >
                    {candidatesQuery.isError ? (
                      <ErrorState
                        error={candidatesQuery.error}
                        onRetry={() => void candidatesQuery.refetch()}
                      />
                    ) : (
                      <ul className="divide-y divide-line-subtle">
                        {candidates.map(renderMemoryRow)}
                      </ul>
                    )}
                  </Panel>
                )}
                {(conflicts.length > 0 || conflictsQuery.isError) && (
                  <Panel
                    title={t("memoryHome.conflictsTitle")}
                    description={t("memoryHome.conflictsDesc")}
                    actions={
                      conflicts.length ? (
                        <StatusBadge tone="warning">{conflicts.length}</StatusBadge>
                      ) : undefined
                    }
                  >
                    {conflictsQuery.isError ? (
                      <ErrorState
                        error={conflictsQuery.error}
                        onRetry={() => void conflictsQuery.refetch()}
                      />
                    ) : (
                      <div className="space-y-3 px-4 py-3">
                        {conflicts.map((conflict) => (
                          <ConflictCard
                            key={conflict.id}
                            conflict={conflict}
                            resolve={resolve}
                            spaceLabel={spaceLabel}
                          />
                        ))}
                      </div>
                    )}
                  </Panel>
                )}
              </div>
            )
          )}

          {view === "timeline" && (
            <Panel
              title={t("memoryHome.timelineTitle")}
              description={t("memoryHome.timelineDesc")}
              actions={
                timelineItems.length ? (
                  <span className="rounded-full bg-surface px-2 py-0.5 text-[10px] font-medium text-ink-subtle ring-1 ring-line-subtle tnum">
                    {timelineItems.length}
                  </span>
                ) : undefined
              }
            >
              {timelineQuery.isLoading ? (
                <Loading />
              ) : timelineQuery.isError ? (
                <ErrorState
                  error={timelineQuery.error}
                  onRetry={() => void timelineQuery.refetch()}
                />
              ) : timelineItems.length ? (
                <ol className="relative space-y-0 px-4 py-2 before:absolute before:bottom-4 before:left-[1.22rem] before:top-4 before:w-px before:bg-line-subtle">
                  {timelineItems.map((item) => (
                    <li key={item.id} className="relative py-3 pl-5">
                      <span
                        aria-hidden
                        className="absolute left-[0.09rem] top-[1.15rem] h-2 w-2 rounded-full bg-accent"
                      />
                      <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-ink-subtle">
                        <span className="font-mono tnum">
                          {timelineDate(item) || t("memoryHome.timelineUnknownDate")}
                        </span>
                        <MemoryTypeBadge type={item.memory_type} />
                        {item.status !== "active" && (
                          <StatusBadge tone={statusTone(item.status)} dot>
                            {statusLabel(t, item.status)}
                          </StatusBadge>
                        )}
                      </div>
                      <p className="mt-1 whitespace-pre-wrap text-[--text-sm] leading-relaxed text-ink">
                        {item.summary || item.text}
                      </p>
                    </li>
                  ))}
                </ol>
              ) : (
                <EmptyState title={t("memoryHome.timelineEmpty")} />
              )}
            </Panel>
          )}
        </div>

        <aside className="min-w-0 xl:sticky xl:top-4">
          <Panel
            title={t("memoryHome.digestTitle")}
            description={t("memoryHome.digestDesc")}
            actions={
              digest.data?.items?.length ? (
                <StatusBadge tone="accent" dot>
                  {t("memoryHome.digestVersion", { version: digest.data.version })}
                </StatusBadge>
              ) : undefined
            }
          >
            {digest.isLoading ? (
              <Loading />
            ) : digest.isError ? (
              <ErrorState error={digest.error} onRetry={() => void digest.refetch()} />
            ) : digest.data?.items?.length ? (
              <ul className="divide-y divide-line-subtle">
                {digest.data.items.map((item) => (
                  <li key={item.id} className="px-4 py-3">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <MemoryTypeBadge type={item.memory_type} />
                      {item.pinned && (
                        <PinIcon className="h-3 w-3 text-accent-ink" aria-hidden />
                      )}
                    </div>
                    <p className="mt-1 text-[--text-sm] leading-relaxed text-ink-muted">
                      {item.summary || item.text}
                    </p>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState title={t("memoryHome.digestEmpty")} />
            )}
          </Panel>
        </aside>
      </div>

      <Modal
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title={t("memoryHome.addTitle")}
        description={t("memoryHome.addModalDesc", { name: selectedCompanionName })}
        footer={
          <div className="flex justify-end gap-2">
            <button
              type="button"
              className="a-btn a-btn-ghost"
              onClick={() => setAddOpen(false)}
            >
              {t("memoryHome.cancel")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-primary"
              disabled={!newText.trim() || action.isPending}
              onClick={() =>
                action.mutate({
                  kind: "add",
                  id: "new",
                  text: newText,
                  companion: selectedCompanion,
                })
              }
            >
              {action.isPending ? t("common.saving") : t("memoryHome.add")}
            </button>
          </div>
        }
      >
        <TextArea
          value={newText}
          onChange={(event) => setNewText(event.target.value)}
          placeholder={t("memoryHome.addPlaceholder")}
          rows={4}
          autoFocus
        />
      </Modal>
    </div>
  );
}
