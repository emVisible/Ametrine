import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "../../api/client";
import { amyAPI } from "../../api/amy";
import { personalAPI } from "../../api/personal";
import { useCurrentUser } from "../../hooks/useAuth";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import type { User } from "../../types/user";
import { MemoryHome } from "./MemoryHome";
import { useMemorySync } from "../../hooks/useMemorySync";
import { E2eeVaultPanel } from "./E2eeVaultPanel";
import { MemorySystemSection } from "./MemorySystemSection";
import { ResponsePreferencesPanel } from "./ResponsePreferencesPanel";
import { SoulPrinciplesPanel } from "./SoulPrinciplesPanel";
import { PersonalCharterPanel } from "./PersonalCharterPanel";
import { InstancePortabilityPanel } from "./InstancePortabilityPanel";
import { AgentsPanel } from "./AgentsPanel";
import {
  EmptyState,
  ErrorState,
  Loading,
  Modal,
  Panel,
  SearchInput,
  StatusBadge,
  Tabs,
  TextArea,
  TextInput,
} from "../ui";
import {
  ArchiveIcon,
  ChevronRightIcon,
  ClockIcon,
} from "../icons";
import type { AmyRecordTab } from "../../utils/amy";

function EventIdButton({ id, onClick }: { id: string; onClick: () => void }) {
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

function SettingsForm({
  initial,
  saving,
  onSave,
  onExport,
  exporting,
  onExportManifest,
  exportingManifest,
}: {
  initial: { actor: string; timezone: string };
  saving: boolean;
  onSave: (body: { actor: string; timezone: string }) => void;
  onExport: () => void;
  exporting: boolean;
  onExportManifest: () => void;
  exportingManifest: boolean;
}) {
  const { t } = useI18n();
  const [actor, setActor] = useState(initial.actor);
  const [timezone, setTimezone] = useState(initial.timezone);
  return (
    <div className="space-y-3 px-4 py-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <TextInput
          label={t("personal.actorLabel")}
          value={actor}
          onChange={(e) => setActor(e.target.value)}
          hint={t("personal.actorHint")}
        />
        <TextInput
          label={t("personal.timezoneLabel")}
          value={timezone}
          onChange={(e) => setTimezone(e.target.value)}
          hint={t("personal.timezoneHint")}
        />
      </div>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="a-btn a-btn-primary"
          disabled={saving || !actor.trim() || !timezone.trim()}
          onClick={() => onSave({ actor, timezone })}
        >
          {t("personal.save")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-ghost"
          disabled={exporting}
          onClick={onExport}
        >
          {t("personal.export")}
        </button>
        <button
          type="button"
          className="a-btn a-btn-ghost"
          disabled={exportingManifest}
          onClick={onExportManifest}
        >
          {exportingManifest
            ? t("personal.manifestExporting")
            : t("personal.manifestExport")}
        </button>
      </div>
    </div>
  );
}

function QuotaBar({
  label,
  used,
  limit,
  unlimited,
}: {
  label: string;
  used: number;
  limit: number;
  unlimited: boolean;
}) {
  const { t } = useI18n();
  const percent = !unlimited && limit > 0
    ? Math.min(100, Math.round((used / limit) * 100))
    : null;
  return (
    <div>
      <div className="flex items-baseline justify-between gap-2">
        <p className="text-[11px] text-ink-subtle">{label}</p>
        <p className="text-[11px] text-ink-muted tnum">
          {unlimited
            ? t("personal.unlimited")
            : `${used.toLocaleString()} / ${limit.toLocaleString()}`}
        </p>
      </div>
      <div className="mt-1 h-[3px] overflow-hidden rounded-full bg-surface-sunken">
        <div
          className={`h-full rounded-full ${percent && percent >= 90 ? "bg-danger" : "bg-accent"}`}
          style={{ width: `${percent ?? 0}%` }}
        />
      </div>
    </div>
  );
}

type SystemSection = "persona" | "agents" | "memory" | "account";

export function AmyRecords({ tab }: { tab: AmyRecordTab }) {
  const { t } = useI18n();
  useMemorySync(tab === "memory" || tab === "timeline" || tab === "system");
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const { data: user } = useCurrentUser();
  const [searchParams, setSearchParams] = useSearchParams();
  const rawSection = searchParams.get("section");
  const systemSection: SystemSection =
    rawSection === "memory" || rawSection === "account" || rawSection === "agents"
      ? rawSection
      : "persona";
  const setSystemSection = (next: SystemSection) => {
    const nextParams = new URLSearchParams(searchParams);
    if (next === "persona") nextParams.delete("section");
    else nextParams.set("section", next);
    setSearchParams(nextParams, { replace: true });
  };
  const [eventId, setEventId] = useState<string | null>(null);
  const [weekKey, setWeekKey] = useState<string | null>(null);
  const [action, setAction] = useState<
    { kind: "retract" | "expiry"; eventId: string } | null
  >(null);
  const [reason, setReason] = useState("");
  const openEvent = (id: string) => {
    setAction(null);
    setReason("");
    setEventId(id);
  };
  // 各 Tab 的查询按当前 Tab 启用：切到记录页时不再顺手拉齐本体、审计等全部接口。
  const memory = useQuery({
    queryKey: ["personal", "memory"],
    queryFn: personalAPI.memory,
    enabled: tab === "system" && systemSection === "memory",
  });
  const act = useMutation({
    mutationFn: (input: { kind: "retract" | "expiry"; eventId: string; reason: string }) =>
      input.kind === "retract"
        ? personalAPI.retract(input.eventId, input.reason)
        : personalAPI.expire(input.eventId, input.reason),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["personal"] });
      toast(t("personal.actionDone"), "success");
      setAction(null);
      setReason("");
      setEventId(null);
    },
    onError: (error: Error) =>
      toast(t("personal.actionFailed", { msg: error.message }), "error"),
  });
  const weeks = useQuery({
    queryKey: ["personal", "periods", "week"],
    queryFn: () => personalAPI.periods("week"),
    enabled: tab === "timeline",
  });
  const eventDetail = useQuery({
    queryKey: ["personal", "event", eventId],
    queryFn: () => personalAPI.ledgerOne(eventId as string),
    enabled: !!eventId,
  });
  const weekDetail = useQuery({
    queryKey: ["personal", "week", weekKey],
    queryFn: () => personalAPI.period("week", weekKey as string),
    enabled: !!weekKey,
  });
  const weekDigest = useQuery({
    queryKey: ["personal", "digest", "week", weekKey],
    queryFn: () => personalAPI.digest("week", weekKey as string),
    enabled: !!weekKey,
  });
  const ontology = useQuery({
    queryKey: ["personal", "ontology"],
    queryFn: personalAPI.ontology,
    enabled: tab === "lineage",
  });
  const aliases = useQuery({
    queryKey: ["personal", "aliases"],
    queryFn: personalAPI.aliases,
    enabled: tab === "lineage",
  });
  const [refText, setRefText] = useState("");
  const resolve = useMutation({
    mutationFn: (text: string) => personalAPI.resolve(text),
  });
  const settings = useQuery({
    queryKey: ["personal", "settings"],
    queryFn: personalAPI.settings,
    enabled: tab === "system" && systemSection === "account",
  });
  const profile = useQuery<User>({
    queryKey: ["user", user?.id],
    queryFn: () => apiClient<User>(`/user/${user?.id}`),
    enabled: tab === "system" && systemSection === "persona" && !!user?.id,
  });
  const soul = useQuery({
    queryKey: ["amy", "soul"],
    queryFn: amyAPI.soul,
    enabled: tab === "system" && systemSection === "persona",
  });
  const saveSettings = useMutation({
    mutationFn: personalAPI.updateSettings,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["personal", "settings"] });
      toast(t("personal.saved"), "success");
    },
    onError: (error: Error) =>
      toast(t("personal.saveFailed", { msg: error.message }), "error"),
  });
  const exportLedger = useMutation({
    mutationFn: personalAPI.exportLedger,
    onSuccess: (blob) => {
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "personal-ledger.jsonl";
      link.click();
      URL.revokeObjectURL(url);
    },
    onError: (error: Error) =>
      toast(t("personal.exportFailed", { msg: error.message }), "error"),
  });
  const exportManifest = useMutation({
    mutationFn: personalAPI.instanceManifest,
    onSuccess: (data) => {
      const blob = new Blob([JSON.stringify(data, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "ametrine-instance-manifest.json";
      link.click();
      URL.revokeObjectURL(url);
      toast(t("personal.manifestExported"), "success");
    },
    onError: (error: Error) =>
      toast(t("personal.manifestFailed", { msg: error.message }), "error"),
  });
  const traces = useQuery({
    queryKey: ["personal", "traces"],
    queryFn: () => personalAPI.traces(20),
    enabled: tab === "system" && systemSection === "account",
  });
  const audit = useQuery({
    queryKey: ["personal", "audit"],
    queryFn: () => personalAPI.audit(20),
    enabled: tab === "system" && systemSection === "account",
  });
  const decisions = useQuery({
    queryKey: ["personal", "decisions"],
    queryFn: personalAPI.decisions,
    enabled: tab === "lineage",
  });
  const closedEntry = eventDetail.data
    ? memory.data?.closed?.find((item) => item.event_id === eventDetail.data!.id)
    : undefined;

  return (
    <>
      {tab === "memory" && <MemoryHome />}

      {tab === "timeline" && (
        <div className="space-y-4">
          <p className="text-[11px] text-ink-subtle">{t("personal.timelineHint")}</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <Link
              to="/amy/day"
              className="a-card flex items-start gap-3 p-4 transition-colors hover:border-accent-border hover:bg-surface-sunken"
            >
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-accent-soft text-accent-ink">
                <ClockIcon className="h-4 w-4" />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block text-[--text-sm] font-medium text-ink">
                  {t("day.title")}
                </span>
                <span className="mt-0.5 block text-[11px] leading-relaxed text-ink-subtle">
                  {t("personal.openDay")}
                </span>
              </span>
              <ChevronRightIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
            </Link>
            <Link
              to="/amy/archive"
              className="a-card flex items-start gap-3 p-4 transition-colors hover:border-accent-border hover:bg-surface-sunken"
            >
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-accent-soft text-accent-ink">
                <ArchiveIcon className="h-4 w-4" />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block text-[--text-sm] font-medium text-ink">
                  {t("archive.title")}
                </span>
                <span className="mt-0.5 block text-[11px] leading-relaxed text-ink-subtle">
                  {t("personal.openArchive")}
                </span>
              </span>
              <ChevronRightIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
            </Link>
          </div>

          <Panel title={t("personal.periods")} description={t("personal.periodsDesc")}>
            {weeks.isLoading ? (
              <Loading />
            ) : weeks.isError ? (
              <ErrorState error={weeks.error} onRetry={() => weeks.refetch()} />
            ) : weeks.data?.length ? (
              <ul className="grid grid-cols-2 gap-px bg-line-subtle sm:grid-cols-4">
                {weeks.data.slice(-8).map((week) => (
                  <li key={week.period_key} className="bg-surface">
                    <button
                      type="button"
                      onClick={() => setWeekKey(week.period_key)}
                      className="w-full px-4 py-3 text-left hover:bg-surface-hover"
                    >
                      <p className="text-[11px] text-ink-subtle tnum">{week.period_key}</p>
                      <p className="mt-0.5 text-[--text-lg] font-semibold text-ink tnum">
                        {week.item_count}
                      </p>
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState title={t("personal.empty")} />
            )}
          </Panel>
        </div>
      )}

      {tab === "lineage" && (
        <div className="space-y-4">
          <p className="text-[11px] text-ink-subtle">{t("personal.lineageHint")}</p>
          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title={t("personal.ontology")} description={t("personal.ontologyDesc")}>
              {ontology.isLoading ? (
                <Loading />
              ) : ontology.isError ? (
                <ErrorState error={ontology.error} onRetry={() => ontology.refetch()} />
              ) : ontology.data ? (
                <div className="px-4 py-3">
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    {[
                      ["entities", "personal.entities"],
                      ["relations", "personal.relations"],
                      ["states", "personal.states"],
                      ["events", "personal.events"],
                    ].map(([key, label]) => (
                      <div key={key}>
                        <p className="text-[11px] text-ink-subtle">{t(label as never)}</p>
                        <p className="text-[--text-lg] font-semibold text-ink tnum">
                          {ontology.data.counts[key as keyof typeof ontology.data.counts]}
                        </p>
                      </div>
                    ))}
                  </div>
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {ontology.data.entities
                      .filter((entity) => entity.type !== "session")
                      .slice(0, 16)
                      .map((entity) => (
                        <span
                          key={entity.id}
                          className="a-badge border-line bg-surface-sunken text-ink-muted"
                        >
                          {entity.type}:{entity.label}
                        </span>
                      ))}
                  </div>
                </div>
              ) : (
                <EmptyState title={t("personal.empty")} />
              )}
            </Panel>

            <Panel title={t("personal.decisions")} description={t("personal.decisionsDesc")}>
              {decisions.isLoading ? (
                <Loading />
              ) : decisions.isError ? (
                <ErrorState error={decisions.error} onRetry={() => decisions.refetch()} />
              ) : decisions.data?.length ? (
                <ul className="divide-y divide-line-subtle">
                  {decisions.data.slice(0, 10).map((lead) => (
                    <li key={`${lead.event_id}-${lead.seq}`} className="px-4 py-2.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <EventIdButton id={lead.event_id} onClick={() => openEvent(lead.event_id)} />
                        <StatusBadge tone={lead.status === "active" ? "success" : "neutral"}>
                          {t(lead.status === "active" ? "personal.active" : "personal.expired")}
                        </StatusBadge>
                        <span className="text-[11px] text-ink-subtle">{lead.actor}</span>
                        <span className="ml-auto text-[11px] text-ink-subtle">
                          {lead.marker}
                        </span>
                      </div>
                      <p className="mt-1 text-[--text-sm] text-ink">{lead.excerpt}</p>
                    </li>
                  ))}
                </ul>
              ) : (
                <EmptyState title={t("personal.empty")} />
              )}
            </Panel>
          </div>

          <Panel title={t("personal.resolve")} description={t("personal.resolveDesc")}>
            <div className="px-4 py-3">
              <div className="flex flex-wrap gap-2">
                <SearchInput
                  value={refText}
                  onValueChange={setRefText}
                  placeholder={t("personal.resolvePlaceholder")}
                  className="flex-1"
                />
                <button
                  type="button"
                  className="a-btn a-btn-primary"
                  disabled={!refText.trim() || resolve.isPending}
                  onClick={() => resolve.mutate(refText)}
                >
                  {t("personal.resolveAction")}
                </button>
              </div>
              {resolve.data && (
                <ul className="mt-3 divide-y divide-line-subtle">
                  {resolve.data.phrases.length ? (
                    resolve.data.phrases.map((item, index) => (
                      <li key={`${item.phrase}-${index}`} className="py-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-[--text-sm] font-medium text-ink">
                            {item.phrase}
                          </span>
                          <StatusBadge
                            tone={item.status === "resolved" ? "success" : "warning"}
                          >
                            {item.status === "resolved"
                              ? t("personal.resolved")
                              : t("personal.unresolved")}
                          </StatusBadge>
                          <span className="ml-auto text-[11px] text-ink-subtle">
                            {item.labels?.join(" / ")}
                          </span>
                        </div>
                        {item.reason && (
                          <p className="mt-1 text-[11px] text-ink-subtle">{item.reason}</p>
                        )}
                      </li>
                    ))
                  ) : (
                    <EmptyState title={t("personal.noReferences")} />
                  )}
                </ul>
              )}
              {aliases.data?.groups.length ? (
                <p className="mt-3 text-[11px] text-ink-subtle">
                  {t("personal.groups", {
                    names: aliases.data.groups.map((g) => g.name).join("、"),
                  })}
                </p>
              ) : null}
            </div>
          </Panel>

          <Panel title={t("personal.houseLinkTitle")} description={t("personal.houseLegacyNote")}>
            <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
              <p className="min-w-0 flex-1 text-[11px] text-ink-subtle">{t("house.desc")}</p>
              <Link to="/amy/house" className="a-btn a-btn-outline !py-1 text-[11px]">
                {t("personal.openHouse")}
                <ChevronRightIcon className="h-3.5 w-3.5" />
              </Link>
            </div>
          </Panel>
        </div>
      )}

      {tab === "system" && (
        <div className="space-y-4">
          <p className="text-[11px] text-ink-subtle">{t("personal.systemHint")}</p>
          <Tabs
            ariaLabel={t("personal.systemTabsAria")}
            value={systemSection}
            onChange={(next) => setSystemSection(next as SystemSection)}
            className="mb-0"
            items={[
              { key: "persona", label: t("personal.systemTabPersona") },
              { key: "agents", label: t("personal.systemTabAgents") },
              { key: "memory", label: t("personal.systemTabMemory") },
              { key: "account", label: t("personal.systemTabAccount") },
            ]}
          />

          {systemSection === "persona" && (
            <div className="grid items-start gap-4 xl:grid-cols-2">
              <Panel
                title={t("personal.responsePrefs")}
                description={t("personal.responsePrefsDesc")}
              >
                {profile.isLoading ? (
                  <Loading />
                ) : profile.isError ? (
                  <ErrorState error={profile.error} onRetry={() => profile.refetch()} />
                ) : profile.data ? (
                  <ResponsePreferencesPanel
                    key={`${profile.data.id}:${profile.dataUpdatedAt}`}
                    user={profile.data}
                  />
                ) : null}
              </Panel>
              <Panel title={t("personal.soulTitle")} description={t("personal.soulDesc")}>
                {soul.isLoading ? (
                  <Loading />
                ) : soul.isError ? (
                  <ErrorState error={soul.error} onRetry={() => soul.refetch()} />
                ) : soul.data ? (
                  <SoulPrinciplesPanel
                    key={soul.data.version}
                    data={soul.data}
                    canEdit={Boolean(user?.permissions?.includes("admin"))}
                  />
                ) : null}
              </Panel>
              <Panel title={t("personal.charterTitle")} description={t("personal.charterDesc")}>
                <PersonalCharterPanel />
              </Panel>
            </div>
          )}

          {systemSection === "agents" && (
            <Panel title={t("agents.title")} description={t("agents.desc")}>
              <div className="px-4 py-3.5">
                <AgentsPanel />
              </div>
            </Panel>
          )}

          {systemSection === "memory" && (
            <div className="space-y-4">
              <MemorySystemSection onOpenEvent={openEvent} />
              <E2eeVaultPanel />
            </div>
          )}

          {systemSection === "account" && (
            <div className="space-y-4">
              <div className="grid items-start gap-4 lg:grid-cols-2">
                <Panel title={t("personal.quota")} description={t("personal.quotaDesc")}>
                  {user ? (
                    <div className="grid gap-4 px-4 py-3">
                      <QuotaBar
                        label={t("personal.dailyQuota")}
                        used={user.daily_token_used}
                        limit={user.daily_token_limit}
                        unlimited={user.daily_unlimited}
                      />
                      <QuotaBar
                        label={t("personal.monthlyQuota")}
                        used={user.monthly_token_used}
                        limit={user.monthly_token_limit}
                        unlimited={user.monthly_unlimited}
                      />
                    </div>
                  ) : (
                    <Loading />
                  )}
                </Panel>

                <Panel title={t("personal.settings")} description={t("personal.settingsDesc")}>
                  {settings.isLoading ? (
                    <Loading />
                  ) : settings.isError ? (
                    <ErrorState error={settings.error} onRetry={() => settings.refetch()} />
                  ) : settings.data ? (
                    <SettingsForm
                      key={`${settings.data.actor}:${settings.data.timezone}`}
                      initial={settings.data}
                      saving={saveSettings.isPending}
                      onSave={(body) => saveSettings.mutate(body)}
                      onExport={() => exportLedger.mutate()}
                      exporting={exportLedger.isPending}
                      onExportManifest={() => exportManifest.mutate()}
                      exportingManifest={exportManifest.isPending}
                    />
                  ) : null}
                </Panel>
              </div>

              <Panel title={t("personal.instanceTitle")} description={t("personal.instanceDesc")}>
                <InstancePortabilityPanel />
              </Panel>

              <Panel title={t("personal.auditTitle")} description={t("personal.tracesDesc")}>
                {audit.data && (
                  <div className="border-b border-line-subtle px-4 py-2">
                    <StatusBadge
                      tone={
                        audit.data.verdict === "replay_ok"
                          ? "success"
                          : audit.data.verdict === "empty"
                            ? "neutral"
                            : "danger"
                      }
                      dot
                    >
                      {audit.data.verdict === "replay_ok"
                        ? t("personal.auditOk", { n: audit.data.total })
                        : audit.data.verdict === "empty"
                          ? t("personal.auditEmpty")
                          : t("personal.auditBroken")}
                    </StatusBadge>
                  </div>
                )}
                {traces.isLoading ? (
                  <Loading />
                ) : traces.isError ? (
                  <ErrorState error={traces.error} onRetry={() => traces.refetch()} />
                ) : traces.data?.length ? (
                  <ul className="divide-y divide-line-subtle">
                    {traces.data.map((trace) => (
                      <li key={trace.id} className="flex flex-wrap items-center gap-2 px-4 py-2.5">
                        <StatusBadge tone="neutral">{trace.kind}</StatusBadge>
                        {trace.target && (
                          <EventIdButton
                            id={trace.target}
                            onClick={() => openEvent(trace.target as string)}
                          />
                        )}
                        <span className="text-[11px] text-ink-subtle">{trace.actor}</span>
                        <span className="min-w-0 flex-1 truncate text-[11px] text-ink-subtle">
                          {trace.reason}
                        </span>
                        <span className="text-[11px] text-ink-subtle">
                          {trace.at.slice(0, 10)}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <EmptyState title={t("personal.empty")} />
                )}
              </Panel>
            </div>
          )}
        </div>
      )}

      <Modal
        open={!!eventId}
        onClose={() => setEventId(null)}
        title={t("personal.event")}
        width="max-w-2xl"
        footer={
          eventDetail.data &&
          ["ask", "answer", "reply", "note"].includes(eventDetail.data.kind) &&
          !closedEntry ? (
            action?.eventId === eventDetail.data.id ? (
              <div className="space-y-2">
                <TextArea
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder={t("personal.reasonPlaceholder")}
                  rows={2}
                  autoFocus
                />
                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    className="a-btn a-btn-ghost"
                    onClick={() => setAction(null)}
                  >
                    {t("personal.cancel")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-primary"
                    disabled={!reason.trim() || act.isPending}
                    onClick={() =>
                      act.mutate({
                        kind: action.kind,
                        eventId: action.eventId,
                        reason,
                      })
                    }
                  >
                    {t("personal.confirm")}
                  </button>
                </div>
              </div>
            ) : (
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  className="a-btn a-btn-ghost"
                  onClick={() =>
                    setAction({ kind: "retract", eventId: eventDetail.data!.id })
                  }
                >
                  {t("personal.retract")}
                </button>
                <button
                  type="button"
                  className="a-btn a-btn-ghost"
                  onClick={() =>
                    setAction({ kind: "expiry", eventId: eventDetail.data!.id })
                  }
                >
                  {t("personal.expire")}
                </button>
              </div>
            )
          ) : undefined
        }
      >
        {eventDetail.isLoading ? (
          <Loading />
        ) : eventDetail.isError ? (
          <ErrorState error={eventDetail.error} />
        ) : eventDetail.data ? (
          <div className="space-y-3 px-4 pb-4">
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-subtle">
              <span className="font-mono">{eventDetail.data.id}</span>
              <span>{eventDetail.data.actor}</span>
              <span>{eventDetail.data.occurred_at.slice(0, 10)}</span>
              <span>{eventDetail.data.kind}</span>
            </div>
            {closedEntry && (
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge
                  tone={closedEntry.status === "retracted" ? "danger" : "neutral"}
                  dot
                >
                  {t(
                    closedEntry.status === "retracted"
                      ? "personal.closedRetracted"
                      : "personal.closedExpired",
                  )}
                </StatusBadge>
                {closedEntry.closed_at && (
                  <span className="text-[11px] text-ink-subtle">
                    {t("personal.closedAt", { date: closedEntry.closed_at })}
                  </span>
                )}
                {closedEntry.reason && (
                  <span className="text-[11px] text-ink-subtle">{closedEntry.reason}</span>
                )}
              </div>
            )}
            <p className="whitespace-pre-wrap text-[--text-sm] text-ink">
              {eventDetail.data.text}
            </p>
          </div>
        ) : null}
      </Modal>

      <Modal
        open={!!weekKey}
        onClose={() => setWeekKey(null)}
        title={t("personal.periodDetail", { key: weekKey ?? "" })}
        width="max-w-2xl"
      >
        {weekDetail.isLoading ? (
          <Loading />
        ) : weekDetail.isError ? (
          <ErrorState error={weekDetail.error} />
        ) : weekDetail.data?.catalog.length ? (
          <div className="max-h-[60vh] overflow-y-auto px-4 pb-4">
            {weekDigest.data && (
              <div className="mb-3 rounded-[--radius-md] border border-line-subtle bg-surface-sunken p-3">
                <p className="text-[11px] text-ink-subtle">
                  {t("personal.digestCount", {
                    count: weekDigest.data.count,
                    days: weekDigest.data.days,
                  })}
                </p>
                <p className="mt-1 text-[--text-sm] text-ink">
                  {weekDigest.data.actors.map((actor) => `${actor.who} ${actor.n}`).join(" · ")}
                </p>
                {weekDigest.data.first_of_day.length > 0 && (
                  <ul className="mt-2 space-y-1">
                    {weekDigest.data.first_of_day.slice(-4).map((line) => (
                      <li key={line.event_id} className="text-[11px] text-ink-muted">
                        <span className="tnum">{line.date.slice(5)}</span>{" "}
                        <span className="text-ink-subtle">{line.actor}</span>{" "}
                        {line.text}
                      </li>
                    ))}
                  </ul>
                )}
                {weekDigest.data.decisions.length > 0 && (
                  <p className="mt-2 text-[11px] text-ink-subtle">
                    {t("personal.digestDecisions", {
                      n: weekDigest.data.decisions.length,
                    })}
                  </p>
                )}
              </div>
            )}
            <ul className="divide-y divide-line-subtle">
              {weekDetail.data.catalog.map((item) => (
                <li key={item.id} className="py-2.5">
                  <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-subtle">
                    <EventIdButton id={item.id} onClick={() => openEvent(item.id)} />
                    <span>{item.date}</span>
                    <span>{item.actor}</span>
                  </div>
                  <p className="mt-1 text-[--text-sm] text-ink">{item.first_line}</p>
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <EmptyState title={t("personal.empty")} />
        )}
      </Modal>
    </>
  );
}
