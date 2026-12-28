import { useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  personalAPI,
  type MemoryCard,
  type MemoryConflict,
} from "../../api/personal";
import { CompanionAvatar } from "./CompanionAvatar";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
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
import { PlusIcon, SettingsIcon } from "../icons";

type ActionVars = { kind: string; id: string; text?: string; companion?: string };
type MemoryView = "all" | "review" | "timeline";

function statusTone(status: string) {
  if (status === "active") return "success";
  if (status === "candidate") return "warning";
  if (status === "contested") return "warning";
  if (status === "retracted" || status === "rejected") return "danger";
  return "neutral";
}

function MemoryCardView({
  item,
  mutation,
  onEdit,
  editing,
  editText,
  setEditText,
  onSave,
  onCancel,
}: {
  item: MemoryCard;
  mutation: { mutate: (body: ActionVars) => void; isPending: boolean };
  onEdit: () => void;
  editing: boolean;
  editText: string;
  setEditText: (value: string) => void;
  onSave: () => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const isCandidate = item.status === "candidate";
  const isWithheld = item.status === "withheld";
  const isArchived = item.status === "archived";
  const isActive = item.status === "active";
  const isRetracted = item.status === "retracted";
  return (
    <li className="rounded-[--radius-lg] border border-line-subtle bg-surface px-3 py-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <StatusBadge tone={statusTone(item.status)} dot>
          {item.memory_type}
        </StatusBadge>
        <span className="text-[10px] text-ink-subtle">{item.space}</span>
        <span className="rounded-full bg-surface-sunken px-2 py-0.5 text-[10px] text-ink-subtle">
          {item.status}
        </span>
        {item.pinned && (
          <span className="rounded-full bg-accent-soft px-2 py-0.5 text-[10px] text-accent-ink">
            {t("memoryHome.pinned")}
          </span>
        )}
        {item.auto_accept_at && isCandidate && (
          <span className="ml-auto text-[10px] text-ink-subtle tnum">
            {item.auto_accept_at.slice(0, 16).replace("T", " ")}
          </span>
        )}
      </div>
      {editing ? (
        <div className="mt-2 space-y-2">
          <TextArea value={editText} onChange={(event) => setEditText(event.target.value)} rows={2} />
          <div className="flex gap-2">
            <button type="button" className="a-btn a-btn-primary !px-2.5 !py-1 text-[11px]" onClick={onSave} disabled={mutation.isPending || !editText.trim()}>
              {t("memoryHome.save")}
            </button>
            <button type="button" className="a-btn a-btn-ghost !px-2.5 !py-1 text-[11px]" onClick={onCancel}>
              {t("memoryHome.cancel")}
            </button>
          </div>
        </div>
      ) : (
        <p className="mt-1.5 whitespace-pre-wrap text-[--text-sm] leading-relaxed text-ink">{item.text}</p>
      )}
      {item.evidence?.length ? (
        <details className="mt-2 text-[10px] text-ink-subtle">
          <summary className="cursor-pointer select-none hover:text-ink-muted">
            {t("memoryHome.evidence")} · {item.evidence.length}
          </summary>
          <ul className="mt-1 space-y-1">
            {item.evidence.slice(0, 5).map((evidence, index) => (
              <li key={`${evidence.source_id}-${index}`} className="break-words rounded bg-surface-sunken px-2 py-1">
                <span className="font-mono">{evidence.source_kind}:{evidence.source_id}</span>
                {evidence.quote ? ` · ${evidence.quote.slice(0, 160)}` : ""}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {!editing && (
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {isCandidate && (
            <>
              <button
                type="button"
                className="a-btn a-btn-primary !px-2 !py-0.5 text-[11px]"
                disabled={mutation.isPending}
                onClick={() => mutation.mutate({ kind: "accept", id: item.id })}
              >
                {t("memoryHome.accept")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                disabled={mutation.isPending}
                onClick={() => mutation.mutate({ kind: "reject", id: item.id })}
              >
                {t("memoryHome.reject")}
              </button>
            </>
          )}
          {isActive && (
            <>
              <button type="button" className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]" onClick={onEdit}>
                {t("memoryHome.edit")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                disabled={mutation.isPending}
                onClick={() => mutation.mutate({ kind: "helpful", id: item.id })}
              >
                {t("memoryHome.helpful")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                disabled={mutation.isPending}
                onClick={() => mutation.mutate({ kind: "wrong", id: item.id })}
              >
                {t("memoryHome.wrong")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                disabled={mutation.isPending}
                onClick={() => mutation.mutate({ kind: "withhold", id: item.id })}
              >
                {t("memoryHome.withdraw")}
              </button>
            </>
          )}
          {isWithheld && (
            <button
              type="button"
              className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
              disabled={mutation.isPending}
              onClick={() => mutation.mutate({ kind: "restore", id: item.id })}
            >
              {t("memoryHome.restore")}
            </button>
          )}
          {isArchived && (
            <button
              type="button"
              className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
              disabled={mutation.isPending}
              onClick={() => mutation.mutate({ kind: "restore_archived", id: item.id })}
            >
              {t("memoryHome.restore")}
            </button>
          )}
          {isRetracted && (
            <button
              type="button"
              className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px] text-danger"
              disabled={mutation.isPending}
              onClick={() => {
                if (window.confirm(t("memoryHome.eraseConfirm"))) {
                  mutation.mutate({ kind: "erase", id: item.id });
                }
              }}
            >
              {t("memoryHome.erase")}
            </button>
          )}
          {item.status !== "retracted" && (
            <button
              type="button"
              className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px] text-danger"
              disabled={mutation.isPending}
              onClick={() => {
                if (window.confirm(t("memoryHome.forgetConfirm"))) {
                  mutation.mutate({ kind: "forget", id: item.id });
                }
              }}
            >
              {t("memoryHome.forget")}
            </button>
          )}
        </div>
      )}
    </li>
  );
}

function ConflictCard({
  conflict,
  resolve,
}: {
  conflict: MemoryConflict;
  resolve: { mutate: (body: { id: string; action: string }) => void; isPending: boolean };
}) {
  const { t } = useI18n();
  return (
    <div className="rounded-[--radius-lg] border border-line-subtle bg-surface p-3">
      <ul className="space-y-1.5">
        {conflict.items.map((item) => (
          <li key={item.id} className="text-[--text-sm] text-ink">
            <span className="mr-1 font-mono text-[10px] text-ink-subtle">{item.memory_type}</span>
            {item.text}
          </li>
        ))}
      </ul>
      <div className="mt-2 flex flex-wrap gap-1.5">
        <button type="button" className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]" disabled={resolve.isPending} onClick={() => resolve.mutate({ id: conflict.id, action: "keep_new" })}>
          {t("memoryHome.accept")} · new
        </button>
        <button type="button" className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]" disabled={resolve.isPending} onClick={() => resolve.mutate({ id: conflict.id, action: "keep_old" })}>
          {t("memoryHome.restore")} · old
        </button>
        <button type="button" className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]" disabled={resolve.isPending} onClick={() => resolve.mutate({ id: conflict.id, action: "keep_both" })}>
          {t("memoryHome.filterAll")} · both
        </button>
        <button type="button" className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px] text-danger" disabled={resolve.isPending} onClick={() => resolve.mutate({ id: conflict.id, action: "reject_all" })}>
          {t("memoryHome.reject")} · all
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
      : [{ id: "amy", name: "Amy", tagline: "", color: "rose", space: "relationship:amy", is_default: true, archived: false }];
  const activeCompanions = companionOptions.filter(
    (companion) => !companion.archived || companion.id === selectedCompanion,
  );
  const selectedCompanionName =
    companionOptions.find((companion) => companion.id === selectedCompanion)?.name ||
    selectedCompanion;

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
  const itemsQuery = useQuery({
    queryKey: ["personal", "memory-home", "items", q, statusFilter, spaceFilter, typeFilter],
    queryFn: () =>
      personalAPI.memoryItems({
        q: q.trim(),
        status: statusFilter === "all" ? undefined : statusFilter,
        space: spaceFilter === "all" ? undefined : spaceFilter,
        memory_type: typeFilter === "all" ? undefined : typeFilter,
        limit: 200,
      }),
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
      } else if (body.kind === "edit") {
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

  const items = itemsQuery.data?.items ?? [];
  const candidates = candidatesQuery.data?.items ?? [];
  const conflicts = conflictsQuery.data?.conflicts ?? [];
  const timelineItems = timelineQuery.data?.items ?? [];
  const reviewCount = candidates.length + conflicts.length;
  const timelineDate = (item: MemoryCard) =>
    (item.observed_at || item.valid_from || item.created_at || "").slice(0, 10);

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
                items.length ? (
                  <span className="rounded-full bg-surface px-2 py-0.5 text-[10px] font-medium text-ink-subtle ring-1 ring-line-subtle tnum">
                    {t("memoryHome.memoryCount", { n: itemsQuery.data?.total ?? items.length })}
                  </span>
                ) : undefined
              }
            >
              <div className="space-y-3 px-4 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <SearchInput value={q} onValueChange={setQ} placeholder={t("memoryHome.searchPlaceholder")} className="min-w-48 flex-1" />
                  <Select
                    aria-label={t("memoryHome.statusLabel")}
                    value={statusFilter}
                    onChange={(value) => setStatusFilter(String(value))}
                    className="!w-auto"
                    options={[
                      { value: "all", label: t("memoryHome.filterAll") },
                      { value: "active", label: t("memoryHome.filterActive") },
                      { value: "candidate", label: t("memoryHome.filterCandidate") },
                      { value: "archived", label: t("memoryHome.filterArchived") },
                      { value: "withheld", label: t("memoryHome.filterWithheld") },
                      { value: "retracted", label: t("memoryHome.filterRetracted") },
                    ]}
                  />
                  <Select
                    aria-label={t("memoryHome.spaceLabel")}
                    value={spaceFilter}
                    onChange={(value) => setSpaceFilter(String(value))}
                    className="!w-auto"
                    options={[
                      { value: "all", label: `${t("memoryHome.spaceLabel")}: ${t("memoryHome.filterAll")}` },
                      { value: "user_core", label: "user_core" },
                      ...companionOptions.map((c) => ({
                        value: c.space,
                        label: `${c.name} · ${c.space}`,
                      })),
                    ]}
                  />
                  <Select
                    aria-label={t("memoryHome.typeLabel")}
                    value={typeFilter}
                    onChange={(value) => setTypeFilter(String(value))}
                    className="!w-auto"
                    options={[
                      { value: "all", label: `${t("memoryHome.typeLabel")}: ${t("memoryHome.filterAll")}` },
                      ...["profile", "preference", "fact", "decision", "commitment", "lesson", "pattern", "relationship", "episode", "boundary", "ritual", "promise"].map((value) => ({ value, label: value })),
                    ]}
                  />
                </div>
                {itemsQuery.isLoading ? <Loading /> : itemsQuery.isError ? (
                  <ErrorState error={itemsQuery.error} onRetry={() => void itemsQuery.refetch()} />
                ) : items.length ? (
                  <ul className="grid gap-2 md:grid-cols-2">
                    {items.map((item) => (
                      <MemoryCardView
                        key={item.id}
                        item={item}
                        mutation={action}
                        editing={editingId === item.id}
                        editText={editText}
                        setEditText={setEditText}
                        onEdit={() => { setEditingId(item.id); setEditText(item.text); }}
                        onSave={() => action.mutate({ kind: "edit", id: item.id, text: editText })}
                        onCancel={() => setEditingId(null)}
                      />
                    ))}
                  </ul>
                ) : (
                  <EmptyState title={t("memoryHome.empty")} />
                )}
              </div>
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
                      <ErrorState error={candidatesQuery.error} onRetry={() => void candidatesQuery.refetch()} />
                    ) : (
                      <ul className="space-y-2 px-4 py-3">
                        {candidates.map((item) => (
                          <MemoryCardView
                            key={item.id}
                            item={item}
                            mutation={action}
                            editing={editingId === item.id}
                            editText={editText}
                            setEditText={setEditText}
                            onEdit={() => { setEditingId(item.id); setEditText(item.text); }}
                            onSave={() => action.mutate({ kind: "accept", id: item.id, text: editText })}
                            onCancel={() => setEditingId(null)}
                          />
                        ))}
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
                      <ErrorState error={conflictsQuery.error} onRetry={() => void conflictsQuery.refetch()} />
                    ) : (
                      <div className="space-y-2 px-4 py-3">
                        {conflicts.map((conflict) => (
                          <ConflictCard key={conflict.id} conflict={conflict} resolve={resolve} />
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
                <ErrorState error={timelineQuery.error} onRetry={() => void timelineQuery.refetch()} />
              ) : timelineItems.length ? (
                <ol className="relative space-y-3 px-4 py-3 before:absolute before:bottom-2 before:left-[1.22rem] before:top-2 before:w-px before:bg-line-subtle">
                  {timelineItems.map((item) => (
                    <li key={item.id} className="relative pl-5">
                      <span
                        aria-hidden
                        className="absolute left-[0.09rem] top-1.5 h-2 w-2 rounded-full bg-accent"
                      />
                      <div className="flex flex-wrap items-center gap-2 text-[10px] text-ink-subtle">
                        <span className="font-mono tnum">
                          {timelineDate(item) || t("memoryHome.timelineUnknownDate")}
                        </span>
                        <StatusBadge tone={statusTone(item.status)}>{item.memory_type}</StatusBadge>
                        {item.status !== "active" && <span>{item.status}</span>}
                      </div>
                      <p className="mt-1 whitespace-pre-wrap text-[--text-sm] leading-relaxed text-ink">
                        {item.summary || item.text}
                      </p>
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="px-4 py-3 text-[11px] text-ink-subtle">{t("memoryHome.timelineEmpty")}</p>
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
              <ul className="space-y-2 px-4 py-3">
                {digest.data.items.map((item) => (
                  <li key={item.id} className="text-[--text-sm] leading-relaxed text-ink">
                    <span className="mr-1.5 font-mono text-[10px] text-ink-subtle">{item.memory_type}</span>
                    {item.summary || item.text}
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
