import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { personalAPI } from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import {
  EmptyState,
  ErrorState,
  Loading,
  Panel,
  SearchInput,
  StatusBadge,
  TextArea,
} from "../ui";
import { ChevronRightIcon } from "../icons";

const PHASE_KEY = {
  labile: "personal.phase.labile",
  stable: "personal.phase.stable",
  dormant: "personal.phase.dormant",
  barred: "personal.phase.barred",
  retired: "personal.phase.retired",
} as const;

function EventIdButton({
  id,
  onClick,
}: {
  id: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="font-mono text-[11px] text-ink-subtle hover:text-accent-ink hover:underline"
    >
      {id}
    </button>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="a-card px-4 py-3">
      <p className="text-[11px] text-ink-subtle">{label}</p>
      <p className="mt-0.5 text-[--text-xl] font-semibold text-ink tnum">
        {value}
      </p>
    </div>
  );
}

export function LegacyMemoryLedger({
  onOpenEvent,
}: {
  onOpenEvent: (id: string) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [query, setQuery] = useState("");
  const [scopeMode, setScopeMode] = useState<"personal" | "all" | "vector">(
    "personal",
  );
  const [note, setNote] = useState("");
  const [brief, setBrief] = useState<string | null>(null);

  const memory = useQuery({
    queryKey: ["personal", "memory"],
    queryFn: personalAPI.memory,
  });
  const ledger = useQuery({
    queryKey: ["personal", "ledger"],
    queryFn: () => personalAPI.ledger(12),
  });
  const search = useQuery({
    queryKey: ["personal", "search", query],
    queryFn: () => personalAPI.search(query, 20),
    enabled: scopeMode === "personal" && query.trim().length > 0,
  });
  const scope = useQuery({
    queryKey: ["personal", "scope-search", query],
    queryFn: () => personalAPI.scopeSearch(query, 20),
    enabled: scopeMode === "all" && query.trim().length > 0,
  });
  const vector = useQuery({
    queryKey: ["personal", "vector-search", query],
    queryFn: () => personalAPI.vectorSearch(query, 20),
    enabled: scopeMode === "vector" && query.trim().length > 0,
  });
  const now = useQuery({
    queryKey: ["personal", "now"],
    queryFn: personalAPI.now,
  });
  const addNote = useMutation({
    mutationFn: (text: string) => personalAPI.append(text),
    onSuccess: (result) => {
      setNote("");
      setBrief(result.brief.text);
      queryClient.invalidateQueries({ queryKey: ["personal"] });
      toast(t("personal.noteSaved"), "success");
    },
    onError: (error: Error) =>
      toast(t("personal.noteFailed", { msg: error.message }), "error"),
  });
  const keep = useMutation({
    mutationFn: (eventId: string) => personalAPI.keep(eventId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["personal"] });
      toast(t("personal.kept"), "success");
    },
    onError: (error: Error) =>
      toast(t("personal.keepFailed", { msg: error.message }), "error"),
  });

  const personalHits =
    scopeMode === "all"
      ? scope.data?.personal ?? []
      : scopeMode === "personal"
        ? search.data ?? []
        : [];
  const documentHits =
    scopeMode === "all"
      ? scope.data?.documents ?? []
      : scopeMode === "vector"
        ? vector.data?.documents ?? []
        : [];
  const hitsLoading =
    scopeMode === "all"
      ? scope.isLoading
      : scopeMode === "vector"
        ? vector.isLoading
        : search.isLoading;

  return (
    <details className="a-card group overflow-hidden">
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-x-2 gap-y-1 px-4 py-3 transition-ui hover:bg-surface-hover [&::-webkit-details-marker]:hidden">
        <ChevronRightIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle transition-ui group-open:rotate-90" />
        <span className="text-[--text-sm] font-medium text-ink">
          {t("personal.legacyTitle")}
        </span>
        <span className="min-w-0 flex-1 text-[11px] text-ink-subtle">
          {t("personal.legacyDesc")}
        </span>
      </summary>

      <div className="space-y-4 border-t border-line-subtle p-4">
        <div className="grid gap-4 lg:grid-cols-2">
          <Panel title={t("personal.nowTitle")} description={t("personal.nowDesc")}>
            {now.isLoading ? (
              <Loading />
            ) : now.isError ? (
              <ErrorState error={now.error} onRetry={() => now.refetch()} />
            ) : now.data?.last_utterance ? (
              <div className="px-4 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <EventIdButton
                    id={now.data.last_utterance.event_id}
                    onClick={() => onOpenEvent(now.data!.last_utterance!.event_id)}
                  />
                  <span className="text-[11px] text-ink-subtle">
                    {now.data.last_utterance.actor} · {now.data.gap.label}
                  </span>
                </div>
                <p className="mt-1 text-[--text-sm] text-ink">
                  {now.data.last_utterance.text}
                </p>
                {now.data.standing.length > 0 && (
                  <div className="mt-3 border-t border-line-subtle pt-2">
                    <p className="text-[11px] text-ink-subtle">
                      {t("personal.standing")}
                    </p>
                    <ul className="mt-1 space-y-1">
                      {now.data.standing.map((lead) => (
                        <li key={lead.event_id} className="text-[11px] text-ink-muted">
                          <EventIdButton
                            id={lead.event_id}
                            onClick={() => onOpenEvent(lead.event_id)}
                          />{" "}
                          {lead.excerpt}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            ) : (
              <EmptyState title={t("personal.empty")} />
            )}
          </Panel>

          <Panel title={t("personal.writeTitle")} description={t("personal.writeDesc")}>
            <div className="space-y-2 px-4 py-3">
              <TextArea
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder={t("personal.writePlaceholder")}
                rows={2}
              />
              {brief && (
                <p className="rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5 text-[11px] text-ink-muted">
                  {brief}
                </p>
              )}
              <div className="flex justify-end">
                <button
                  type="button"
                  className="a-btn a-btn-primary"
                  disabled={!note.trim() || addNote.isPending}
                  onClick={() => addNote.mutate(note)}
                >
                  {t("personal.writeAction")}
                </button>
              </div>
            </div>
          </Panel>
        </div>

        {memory.isLoading ? (
          <Loading label={t("personal.loading")} />
        ) : memory.isError ? (
          <ErrorState error={memory.error} onRetry={() => memory.refetch()} />
        ) : (
          <>
            <section>
              <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                <Stat label={t("personal.holding")} value={memory.data?.holding ?? 0} />
                <Stat label={t("personal.labile")} value={memory.data?.counts.labile ?? 0} />
                <Stat label={t("personal.stable")} value={memory.data?.counts.stable ?? 0} />
                <Stat label={t("personal.barred")} value={memory.data?.counts.barred ?? 0} />
              </div>
              <p className="mt-2 text-[11px] text-ink-subtle">
                {t("personal.statsHint")}
              </p>
            </section>

            <div className="grid gap-4 lg:grid-cols-2">
              <Panel title={t("personal.searchTitle")} description={t("personal.searchDesc")}>
                <div className="px-4 py-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <SearchInput
                      value={query}
                      onValueChange={setQuery}
                      placeholder={t("personal.searchPlaceholder")}
                      className="min-w-48 flex-1"
                    />
                    <div className="flex gap-1">
                      <button
                        type="button"
                        className={`a-btn !px-2 !py-1 text-[11px] ${scopeMode === "personal" ? "a-btn-primary" : "a-btn-ghost"}`}
                        onClick={() => setScopeMode("personal")}
                      >
                        {t("personal.scopePersonal")}
                      </button>
                      <button
                        type="button"
                        className={`a-btn !px-2 !py-1 text-[11px] ${scopeMode === "all" ? "a-btn-primary" : "a-btn-ghost"}`}
                        onClick={() => setScopeMode("all")}
                      >
                        {t("personal.scopeAll")}
                      </button>
                      <button
                        type="button"
                        className={`a-btn !px-2 !py-1 text-[11px] ${scopeMode === "vector" ? "a-btn-primary" : "a-btn-ghost"}`}
                        onClick={() => setScopeMode("vector")}
                      >
                        {t("personal.scopeVector")}
                      </button>
                    </div>
                  </div>
                  {query.trim() && (
                    <div className="mt-3">
                      {hitsLoading ? (
                        <Loading />
                      ) : (
                        <>
                          {personalHits.length ? (
                            <ul className="divide-y divide-line-subtle">
                              {personalHits.map((row) => (
                                <li key={row.id} className="flex gap-3 py-2">
                                  <span className="w-20 shrink-0">
                                    <EventIdButton id={row.id} onClick={() => onOpenEvent(row.id)} />
                                  </span>
                                  <span className="min-w-0 flex-1 text-[--text-sm] text-ink">
                                    {row.text}
                                  </span>
                                </li>
                              ))}
                            </ul>
                          ) : (
                            <EmptyState title={t("personal.searchEmpty")} />
                          )}
                          {(scopeMode === "all" || scopeMode === "vector") && (
                            <div className="mt-3 border-t border-line-subtle pt-3">
                              <p className="mb-2 text-[11px] text-ink-subtle">
                                {t("personal.documents")}
                              </p>
                              {scopeMode === "vector" && vector.data?.degraded && (
                                <p className="mb-2 text-[11px] text-warning">
                                  {t("personal.vectorDegraded", { reason: vector.data.reason ?? "" })}
                                </p>
                              )}
                              {documentHits.length ? (
                                <ul className="divide-y divide-line-subtle">
                                  {documentHits.map((row) => (
                                    <li key={row.id} className="py-2">
                                      <p className="text-[--text-sm] font-medium text-ink">
                                        {row.title}
                                      </p>
                                      <p className="mt-0.5 text-[11px] text-ink-subtle">
                                        {row.database} / {row.collection}
                                      </p>
                                      <p className="mt-1 text-[--text-sm] text-ink-muted">
                                        {row.excerpt}
                                      </p>
                                    </li>
                                  ))}
                                </ul>
                              ) : (
                                <p className="text-[11px] text-ink-subtle">
                                  {t("personal.documentsEmpty")}
                                </p>
                              )}
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  )}
                </div>
              </Panel>

              <Panel
                title={t("personal.recent")}
                description={t("personal.recentDesc", {
                  count: memory.data?.items.length ?? 0,
                })}
              >
                {memory.data?.items.length ? (
                  <ul className="divide-y divide-line-subtle">
                    {memory.data.items.map((item) => (
                      <li key={item.event_id} className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-2">
                          <EventIdButton
                            id={item.event_id}
                            onClick={() => onOpenEvent(item.event_id)}
                          />
                          <StatusBadge
                            tone={item.phase === "stable" ? "success" : "accent"}
                            dot
                          >
                            {t(PHASE_KEY[item.phase])}
                          </StatusBadge>
                          <span className="text-[11px] text-ink-subtle">
                            {item.date} · {item.actor}
                          </span>
                          <span className="ml-auto text-[11px] text-ink-subtle tnum">
                            {t("personal.strength", { value: item.strength })}
                          </span>
                          {item.phase === "labile" && (
                            <button
                              type="button"
                              className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                              disabled={keep.isPending}
                              onClick={() => keep.mutate(item.event_id)}
                            >
                              {t("personal.keep")}
                            </button>
                          )}
                        </div>
                        <p className="mt-1 text-[--text-sm] text-ink">{item.excerpt}</p>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <EmptyState title={t("personal.empty")} />
                )}
              </Panel>

              <Panel title={t("personal.closedTitle")} description={t("personal.closedDesc")}>
                {memory.data?.closed?.length ? (
                  <ul className="divide-y divide-line-subtle">
                    {memory.data.closed.map((item) => (
                      <li key={item.event_id} className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-2">
                          <EventIdButton
                            id={item.event_id}
                            onClick={() => onOpenEvent(item.event_id)}
                          />
                          <StatusBadge
                            tone={item.status === "retracted" ? "danger" : "neutral"}
                            dot
                          >
                            {t(
                              item.status === "retracted"
                                ? "personal.closedRetracted"
                                : "personal.closedExpired",
                            )}
                          </StatusBadge>
                          <span className="text-[11px] text-ink-subtle">
                            {item.actor} · {item.date}
                          </span>
                          {item.closed_at && (
                            <span className="ml-auto text-[11px] text-ink-subtle tnum">
                              {t("personal.closedAt", { date: item.closed_at })}
                            </span>
                          )}
                        </div>
                        <p className="mt-1 text-[--text-sm] text-ink-muted">{item.excerpt}</p>
                        {item.reason && (
                          <p className="mt-1 text-[11px] text-ink-subtle">{item.reason}</p>
                        )}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="px-4 py-3 text-[11px] text-ink-subtle">
                    {t("personal.closedEmpty")}
                  </p>
                )}
              </Panel>

              <Panel title={t("personal.ledger")} description={t("personal.ledgerDesc")}>
                {ledger.isLoading ? (
                  <Loading />
                ) : ledger.isError ? (
                  <ErrorState error={ledger.error} onRetry={() => ledger.refetch()} />
                ) : ledger.data?.length ? (
                  <ul className="divide-y divide-line-subtle">
                    {ledger.data.map((row) => (
                      <li
                        key={row.id}
                        className="flex flex-wrap gap-x-3 gap-y-1 px-4 py-2.5 sm:flex-nowrap"
                      >
                        <span className="w-20 shrink-0">
                          <EventIdButton id={row.id} onClick={() => onOpenEvent(row.id)} />
                        </span>
                        <span className="w-14 shrink-0 truncate text-[11px] text-ink-subtle">
                          {row.actor}
                        </span>
                        <span className="order-last w-full min-w-0 text-[--text-sm] text-ink sm:order-none sm:w-auto sm:flex-1 sm:truncate">
                          {row.text}
                        </span>
                        <span className="ml-auto shrink-0 text-[11px] text-ink-subtle sm:ml-0">
                          {row.occurred_at.slice(0, 10)}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <EmptyState title={t("personal.empty")} />
                )}
              </Panel>
            </div>
          </>
        )}
      </div>
    </details>
  );
}
