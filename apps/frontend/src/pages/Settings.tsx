// src/pages/Settings.tsx
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "../api/client";
import useAuthStore from "../stores/useAuthStore";
import { speechRecognitionAvailable, useDevicePrefs } from "../stores/devicePrefs";
import { useTheme } from "../hooks/useTheme";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import { LangSwitcher } from "../i18n/I18nProvider";
import { intlLocale, type MsgKey } from "../i18n";
import { PAGE_CONTAINER, PageHeader, Select, Tabs, TextArea } from "../components/ui";
import { MobileDevicesPanel } from "../components/mobile/MobileDevicesPanel";
import { DeviceCapabilityPanel } from "../components/DeviceCapabilityPanel";
import { BreakGlassPanel } from "../components/BreakGlassPanel";
import { TenantRootPolicyPanel } from "../components/TenantRootPolicyPanel";
import { TenantRolesPanel } from "../components/TenantRolesPanel";
import { OfflinePanel } from "../components/OfflinePanel";
import { ShareContractsPanel } from "../components/ShareContractsPanel";
import { PaosEvalPanel } from "../components/PaosEvalPanel";
import { KernelPanel } from "../components/KernelPanel";
import { AgentPolicyPanel } from "../components/AgentPolicyPanel";
import { useCurrentUser, useIsAdmin } from "../hooks/useAuth";
import { CheckIcon, InfoIcon, MoonIcon, SunIcon, WarningIcon } from "../components/icons";
import { getAmyScope, type AmyDefaults, type AmySourceRef, type MemoryPreferences } from "../api/amy";
import type { User } from "../types/user";
import {
  CAP_BREAK_GLASS_APPROVE,
  CAP_MEMBERS_MANAGE,
  CAP_SETTINGS_MANAGE,
} from "../utils/capabilities";

import { resolveSettingsTab, type Tab } from "../utils/settings";

/** 存文案键而不是文案：切语言时不必重建这张表 */
const TABS: { key: Tab; labelKey: MsgKey }[] = [
  { key: "general", labelKey: "settings.tabGeneral" },
  { key: "agent", labelKey: "settings.tabAgent" },
  { key: "quota", labelKey: "settings.tabQuota" },
  { key: "devices", labelKey: "settings.tabDevices" },
  { key: "offline", labelKey: "settings.tabOffline" },
  { key: "share", labelKey: "settings.tabShare" },
];

function FieldRow({
  title,
  description,
  note,
  children,
}: {
  title: string;
  description: string;
  /** 整幅宽度的补充说明，渲染在行下方。
      长文案塞进右侧控件列会把那一列撑到换行，行解剖就和别的行不一致了 —— 语音输入那条就是这样歪掉的。 */
  note?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="py-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[--text-sm] font-medium text-ink">{title}</p>
          <p className="mt-0.5 text-[11px] text-ink-subtle">{description}</p>
        </div>
        <div className="shrink-0">{children}</div>
      </div>
      {note && <div className="mt-2 text-[11px] leading-relaxed text-ink-subtle">{note}</div>}
    </div>
  );
}

/**
 * 表单初值来自服务端。用「按用户 id 重挂载 + 惰性初始化」取代
 * useEffect 里的 setState —— 后者会触发级联渲染（lint 的 set-state-in-effect）。
 */
function defaultAmyDefaults(): AmyDefaults {
  return {
    knowledge_default_enabled: false,
    knowledge_default_scope: { mode: "auto", sources: [] },
  };
}

function defaultMemoryPreferences(): MemoryPreferences {
  return {
    auto_maintenance: true,
    auto_accept_hours: 72,
    llm_extraction: true,
    daily_llm_limit: 20,
    graph_recall: true,
    semantic_recall: true,
    remote_embedding_allowed: true,
    injection: {
      style: "warm",
      proactive_mentions: true,
      sensitive_default: "ask",
      custom: "",
    },
  };
}

function PreferencesPanel({ user }: { user: User }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const { t } = useI18n();
  const { theme, toggle } = useTheme();

  const [preferences, setPreferences] = useState<Record<string, unknown>>(
    () => (user.preferences as Record<string, unknown>) ?? {},
  );

  const save = useMutation({
    mutationFn: () =>
      apiClient(`/user/${user.id}`, {
        method: "PATCH",
        body: { preferences },
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["user", user.id] });
      // New-chat defaults (KB + memory) are read from /current by AmyThread.
      queryClient.invalidateQueries({ queryKey: ["currentUser"] });
      toast(t("settings.prefsSaved"), "success");
    },
    onError: (e: Error) => toast(t("common.saveFailed", { msg: e.message }), "error"),
  });

  const voiceOn = useDevicePrefs((s) => s.voiceInput);
  const setVoiceInput = useDevicePrefs((s) => s.setVoiceInput);
  const speechOk = speechRecognitionAvailable();

  const update = (key: string, value: unknown) =>
    setPreferences((prev) => ({ ...prev, [key]: value }));

  const rawAmyDefaults = (preferences.amy_defaults as AmyDefaults | undefined) ?? defaultAmyDefaults();
  const amyDefaults: AmyDefaults = {
    ...defaultAmyDefaults(),
    ...rawAmyDefaults,
    knowledge_default_scope: {
      ...defaultAmyDefaults().knowledge_default_scope,
      ...(rawAmyDefaults.knowledge_default_scope || {}),
      sources: rawAmyDefaults.knowledge_default_scope?.sources || [],
    },
  };
  const memoryPrefs: MemoryPreferences = {
    ...defaultMemoryPreferences(),
    ...((preferences.memory as MemoryPreferences | undefined) || {}),
    injection: {
      ...defaultMemoryPreferences().injection,
      ...(((preferences.memory as MemoryPreferences | undefined)?.injection) || {}),
    },
  };
  const scopeSourcesQuery = useQuery({
    queryKey: ["amy", "scope"],
    queryFn: getAmyScope,
    enabled: amyDefaults.knowledge_default_enabled,
    staleTime: 30_000,
  });
  const availableScopeSources = scopeSourcesQuery.data?.available ?? [];
  const updateAmyDefaults = (next: AmyDefaults) => update("amy_defaults", next);
  const updateMemoryPrefs = (next: MemoryPreferences) => update("memory", next);
  const sourceSelected = (source: AmySourceRef) =>
    amyDefaults.knowledge_default_scope.sources.some(
      (item) =>
        item.database_name === source.database_name &&
        item.collection_name === source.collection_name,
    );
  const toggleDefaultSource = (source: AmySourceRef) => {
    const current = amyDefaults.knowledge_default_scope.sources;
    const exists = sourceSelected(source);
    const nextSources = exists
      ? current.filter(
          (item) =>
            !(item.database_name === source.database_name &&
              item.collection_name === source.collection_name),
        )
      : [...current, source];
    updateAmyDefaults({
      ...amyDefaults,
      knowledge_default_scope: {
        mode: "explicit",
        sources: nextSources,
      },
    });
  };

  return (
    <section className="a-card px-4">
      <div className="divide-y divide-line-subtle">
        <FieldRow
          title={t("settings.theme")}
          description={t("settings.themeDesc")}
        >
          <button
            type="button"
            onClick={toggle}
            className="a-btn a-btn-outline !py-1"
          >
            {theme === "dark" ? (
              <SunIcon className="h-3.5 w-3.5" />
            ) : (
              <MoonIcon className="h-3.5 w-3.5" />
            )}
            {theme === "dark" ? t("settings.dark") : t("settings.light")}
          </button>
        </FieldRow>

        <FieldRow
          title={t("settings.model")}
          description={t("settings.modelDesc")}
        >
          <Select
            aria-label={t("settings.model")}
            value={(preferences.model as string) || "default"}
            onChange={(v) => update("model", String(v))}
            className="!w-auto"
            panelClassName="w-44"
            options={[
              { value: "default", label: t("settings.systemDefault") },
              { value: "qwen", label: "Qwen" },
              { value: "deepseek", label: "DeepSeek" },
            ]}
          />
        </FieldRow>

        <FieldRow title={t("settings.uiLang")} description={t("settings.uiLangDesc")}>
          {/* 以前这里写的是 preferences.language —— 全站没人读它，是个死控件；
              现在直接接真正的语言开关（界面语言即时生效，记在本机） */}
          <LangSwitcher />
        </FieldRow>

        <FieldRow
          title={t("settings.voiceInput")}
          description={t("settings.voiceDesc")}
          note={
            /* 联网前提是硬信息，不能只写在 tooltip 里：这决定内网部署能不能开 */
            <span className="flex items-start gap-1.5">
              <InfoIcon className="mt-0.5 h-3 w-3 shrink-0" />
              {speechOk ? t("settings.voiceNet") : t("settings.voiceUnsupported")}
            </span>
          }
        >
          <button
            type="button"
            role="switch"
            aria-checked={voiceOn}
            disabled={!speechOk}
            onClick={() => setVoiceInput(!voiceOn)}
            className={`a-btn !py-1 ${voiceOn ? "a-btn-primary" : "a-btn-outline"}`}
          >
            {voiceOn ? t("settings.voiceOn") : t("settings.voiceOff")}
          </button>
        </FieldRow>
      </div>

        <div className="py-3">
          <p className="text-[--text-sm] font-medium text-ink">{t("settings.amyDefaultsTitle")}</p>
          <p className="mt-0.5 text-[11px] text-ink-subtle">{t("settings.amyDefaultsDesc")}</p>
          <div className="mt-3 space-y-2 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/50 p-3">
            <FieldRow title={t("settings.knowledgeDefault")} description={t("settings.knowledgeDefaultDesc")}>
              <button
                type="button"
                role="switch"
                aria-checked={amyDefaults.knowledge_default_enabled}
                onClick={() =>
                  updateAmyDefaults({
                    ...amyDefaults,
                    knowledge_default_enabled: !amyDefaults.knowledge_default_enabled,
                  })
                }
                className={`a-btn !py-1 ${amyDefaults.knowledge_default_enabled ? "a-btn-primary" : "a-btn-outline"}`}
              >
                {amyDefaults.knowledge_default_enabled ? t("settings.on") : t("settings.off")}
              </button>
            </FieldRow>
            {amyDefaults.knowledge_default_enabled && (
              <>
                <FieldRow title={t("settings.defaultScope")} description={t("settings.scopePickHint")}>
                  <Select
                    aria-label={t("settings.defaultScope")}
                    value={amyDefaults.knowledge_default_scope.mode}
                    onChange={(value) =>
                      updateAmyDefaults({
                        ...amyDefaults,
                        knowledge_default_scope: {
                          mode: value === "explicit" ? "explicit" : "auto",
                          sources:
                            value === "explicit"
                              ? amyDefaults.knowledge_default_scope.sources
                              : [],
                        },
                      })
                    }
                    className="!w-auto"
                    options={[
                      { value: "auto", label: t("settings.scopeAutoAll") },
                      { value: "explicit", label: t("settings.scopeExplicit") },
                    ]}
                  />
                </FieldRow>
                {amyDefaults.knowledge_default_scope.mode === "explicit" && (
                  <div className="rounded-[--radius-md] border border-line-subtle bg-surface px-3 py-2">
                    {scopeSourcesQuery.isLoading ? (
                      <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
                    ) : scopeSourcesQuery.isError ? (
                      <p className="text-[11px] text-danger">
                        {t("settings.scopeLoadFailed", { msg: (scopeSourcesQuery.error as Error).message })}
                      </p>
                    ) : availableScopeSources.length === 0 ? (
                      <p className="text-[11px] text-ink-subtle">{t("settings.scopeEmpty")}</p>
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {availableScopeSources.map((source) => {
                          const key = `${source.database_name}/${source.collection_name}`;
                          const selected = sourceSelected(source);
                          return (
                            <button
                              key={key}
                              type="button"
                              aria-pressed={selected}
                              onClick={() => toggleDefaultSource(source)}
                              className={`rounded-full border px-2.5 py-1 text-[11px] transition-ui ${
                                selected
                                  ? "border-accent-border bg-accent-soft text-accent-ink"
                                  : "border-line bg-surface text-ink-muted hover:border-line-strong hover:text-ink"
                              }`}
                            >
                              {source.database_name} / {source.collection_name}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        </div>

        <div className="py-3">
          <p className="text-[--text-sm] font-medium text-ink">{t("settings.memoryTitle")}</p>
          <p className="mt-0.5 text-[11px] text-ink-subtle">{t("settings.memoryDesc")}</p>
          <div className="mt-3 space-y-2 rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/50 p-3">
            <FieldRow title={t("settings.autoMaintenance")} description={t("settings.autoMaintenanceDesc")}>
              <button
                type="button"
                role="switch"
                aria-checked={memoryPrefs.auto_maintenance}
                onClick={() =>
                  updateMemoryPrefs({ ...memoryPrefs, auto_maintenance: !memoryPrefs.auto_maintenance })
                }
                className={`a-btn !py-1 ${memoryPrefs.auto_maintenance ? "a-btn-primary" : "a-btn-outline"}`}
              >
                {memoryPrefs.auto_maintenance ? t("settings.on") : t("settings.off")}
              </button>
            </FieldRow>
            <FieldRow title={t("settings.autoAcceptHours")} description={t("settings.memoryDesc")}>
              <Select
                aria-label={t("settings.autoAcceptHours")}
                value={String(memoryPrefs.auto_accept_hours)}
                onChange={(value) =>
                  updateMemoryPrefs({ ...memoryPrefs, auto_accept_hours: Number(value) })
                }
                className="!w-auto"
                options={[
                  { value: "0", label: t("settings.autoAcceptNever") },
                  { value: "24", label: t("settings.autoAccept24") },
                  { value: "48", label: t("settings.autoAccept48") },
                  { value: "72", label: t("settings.autoAccept72") },
                  { value: "168", label: t("settings.autoAccept168") },
                ]}
              />
            </FieldRow>
            <FieldRow title={t("settings.llmExtraction")} description={t("settings.llmExtractionDesc")}>
              <button
                type="button"
                role="switch"
                aria-checked={memoryPrefs.llm_extraction}
                onClick={() =>
                  updateMemoryPrefs({ ...memoryPrefs, llm_extraction: !memoryPrefs.llm_extraction })
                }
                className={`a-btn !py-1 ${memoryPrefs.llm_extraction ? "a-btn-primary" : "a-btn-outline"}`}
              >
                {memoryPrefs.llm_extraction ? t("settings.on") : t("settings.off")}
              </button>
            </FieldRow>
            <FieldRow title={t("settings.dailyLlmLimit")} description={t("settings.dailyLlmLimitDesc")}>
              <Select
                aria-label={t("settings.dailyLlmLimit")}
                value={String(memoryPrefs.daily_llm_limit)}
                onChange={(value) =>
                  updateMemoryPrefs({ ...memoryPrefs, daily_llm_limit: Number(value) })
                }
                className="!w-auto"
                options={[
                  { value: "0", label: t("settings.llmLimitOff") },
                  { value: "5", label: "5" },
                  { value: "10", label: "10" },
                  { value: "20", label: "20" },
                  { value: "50", label: "50" },
                  { value: "100", label: "100" },
                ]}
              />
            </FieldRow>
            <FieldRow title={t("settings.graphRecall")} description={t("settings.graphRecallDesc")}>
              <button
                type="button"
                role="switch"
                aria-checked={memoryPrefs.graph_recall}
                onClick={() =>
                  updateMemoryPrefs({ ...memoryPrefs, graph_recall: !memoryPrefs.graph_recall })
                }
                className={`a-btn !py-1 ${memoryPrefs.graph_recall ? "a-btn-primary" : "a-btn-outline"}`}
              >
                {memoryPrefs.graph_recall ? t("settings.on") : t("settings.off")}
              </button>
            </FieldRow>
            <FieldRow title={t("settings.semanticRecall")} description={t("settings.semanticRecallDesc")}>
              <button
                type="button"
                role="switch"
                aria-checked={memoryPrefs.semantic_recall}
                onClick={() =>
                  updateMemoryPrefs({
                    ...memoryPrefs,
                    semantic_recall: !memoryPrefs.semantic_recall,
                  })
                }
                className={`a-btn !py-1 ${memoryPrefs.semantic_recall ? "a-btn-primary" : "a-btn-outline"}`}
              >
                {memoryPrefs.semantic_recall ? t("settings.on") : t("settings.off")}
              </button>
            </FieldRow>
            {memoryPrefs.semantic_recall && (
              <FieldRow
                title={t("settings.remoteEmbeddingAllowed")}
                description={t("settings.remoteEmbeddingAllowedDesc")}
              >
                <button
                  type="button"
                  role="switch"
                  aria-checked={memoryPrefs.remote_embedding_allowed}
                  onClick={() =>
                    updateMemoryPrefs({
                      ...memoryPrefs,
                      remote_embedding_allowed: !memoryPrefs.remote_embedding_allowed,
                    })
                  }
                  className={`a-btn !py-1 ${memoryPrefs.remote_embedding_allowed ? "a-btn-primary" : "a-btn-outline"}`}
                >
                  {memoryPrefs.remote_embedding_allowed ? t("settings.on") : t("settings.off")}
                </button>
              </FieldRow>
            )}
            <FieldRow title={t("settings.injectionStyle")} description={t("settings.injectionStyleDesc")}>
              <Select
                aria-label={t("settings.injectionStyle")}
                value={memoryPrefs.injection.style}
                onChange={(value) =>
                  updateMemoryPrefs({
                    ...memoryPrefs,
                    injection: {
                      ...memoryPrefs.injection,
                      style: value as MemoryPreferences["injection"]["style"],
                    },
                  })
                }
                className="!w-auto"
                options={[
                  { value: "warm", label: t("settings.styleWarm") },
                  { value: "concise", label: t("settings.styleConcise") },
                  { value: "narrative", label: t("settings.styleNarrative") },
                  { value: "custom", label: t("settings.styleCustom") },
                ]}
              />
            </FieldRow>
            <FieldRow title={t("settings.proactiveMentions")} description={t("settings.proactiveMentionsDesc")}>
              <button
                type="button"
                role="switch"
                aria-checked={memoryPrefs.injection.proactive_mentions}
                onClick={() =>
                  updateMemoryPrefs({
                    ...memoryPrefs,
                    injection: {
                      ...memoryPrefs.injection,
                      proactive_mentions: !memoryPrefs.injection.proactive_mentions,
                    },
                  })
                }
                className={`a-btn !py-1 ${memoryPrefs.injection.proactive_mentions ? "a-btn-primary" : "a-btn-outline"}`}
              >
                {memoryPrefs.injection.proactive_mentions ? t("settings.on") : t("settings.off")}
              </button>
            </FieldRow>
            <FieldRow title={t("settings.sensitiveDefault")} description={t("settings.memoryDesc")}>
              <Select
                aria-label={t("settings.sensitiveDefault")}
                value={memoryPrefs.injection.sensitive_default}
                onChange={(value) =>
                  updateMemoryPrefs({
                    ...memoryPrefs,
                    injection: {
                      ...memoryPrefs.injection,
                      sensitive_default: value as MemoryPreferences["injection"]["sensitive_default"],
                    },
                  })
                }
                className="!w-auto"
                options={[
                  { value: "ask", label: t("settings.sensitiveAsk") },
                  { value: "acknowledge", label: t("settings.sensitiveAcknowledge") },
                  { value: "avoid", label: t("settings.sensitiveAvoid") },
                ]}
              />
            </FieldRow>
            {memoryPrefs.injection.style === "custom" && (
              <div>
                <p className="text-[11px] font-medium text-ink-muted">{t("settings.customInjection")}</p>
                <TextArea
                  value={memoryPrefs.injection.custom}
                  onChange={(event) =>
                    updateMemoryPrefs({
                      ...memoryPrefs,
                      injection: { ...memoryPrefs.injection, custom: event.target.value.slice(0, 500) },
                    })
                  }
                  placeholder={t("settings.customInjectionPlaceholder")}
                  rows={2}
                  className="mt-1"
                />
                <p className="mt-1 text-[10px] text-ink-subtle">{t("settings.customInjectionHint")}</p>
              </div>
            )}
          </div>
        </div>
      <div className="flex justify-end border-t border-line-subtle py-3">
        <button
          type="button"
          onClick={() => save.mutate()}
          disabled={save.isPending}
          className="a-btn a-btn-primary"
        >
          {save.isSuccess && <CheckIcon className="h-3.5 w-3.5" />}
          {save.isPending ? t("common.saving") : t("settings.savePrefs")}
        </button>
      </div>
    </section>
  );
}

/**
 * 用量配额：只读。
 *
 * 配额是管理员的资源策略，不是个人偏好 —— 以前这一页让用户自己点一下就把自己
 * 的日限从 10 万改成 1000 万（后端 PATCH 只挡了 role_id）。现在改的口在
 * 「组织与权限」里（管理员侧），这一页只回答「我用了多少、上限是多少」。
 */
function QuotaPanel({ user }: { user: User }) {
  const { t } = useI18n();
  // /user/{id} 返回的是 User（没有 permissions 字段），管理员身份看 role_id：3 = 管理员
  const isAdmin = user.role_id === 3;

  const rows = [
    {
      key: "daily",
      title: t("settings.dailyLimit"),
      used: user.daily_token_used ?? 0,
      limit: user.daily_token_limit ?? 0,
    },
    {
      key: "monthly",
      title: t("settings.monthlyLimit"),
      used: user.monthly_token_used ?? 0,
      limit: user.monthly_token_limit ?? 0,
    },
  ];

  return (
    <section className="a-card divide-y divide-line-subtle px-4">
      {rows.map((row) => {
        const pct =
          row.limit > 0 ? Math.min(100, Math.round((row.used / row.limit) * 100)) : 0;
        return (
          <div key={row.key} className="py-4">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <p className="text-[--text-sm] font-medium text-ink">{row.title}</p>
              <p className="text-[11px] text-ink-subtle tnum">
                {t("settings.quotaUsed", {
                  used: row.used.toLocaleString(intlLocale()),
                  limit: row.limit.toLocaleString(intlLocale()),
                })}
              </p>
            </div>
            <div
              className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-sunken"
              role="progressbar"
              aria-label={row.title}
              aria-valuenow={pct}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div
                className={`h-full rounded-full ${pct >= 90 ? "bg-warning" : "bg-accent"}`}
                style={{ width: `${Math.max(pct, 2)}%` }}
              />
            </div>
          </div>
        );
      })}

      <p className="flex items-start gap-2 py-3 text-[11px] leading-relaxed text-ink-muted">
        <InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-subtle" aria-hidden />
        <span>
          {isAdmin ? t("settings.quotaManagedAdmin") : t("settings.quotaManaged")}{" "}
          {isAdmin && (
            <Link to="/admin/access" className="text-accent-ink hover:underline">
              {t("page.access")}
            </Link>
          )}
        </span>
      </p>

      {/* 限额目前不拦截任何请求：与其让人以为改了数字就生效，不如把状态写在脸上 */}
      <p className="flex items-start gap-2 py-3 text-[11px] leading-relaxed text-warning">
        <WarningIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
        <span>{t("settings.quotaNotEnforced")}</span>
      </p>
    </section>
  );
}

export default function SettingsPage() {
  const storedUser = useAuthStore((s) => s.user);
  const token = useAuthStore((s) => s.token);
  const { t } = useI18n();
  const [searchParams, setSearchParams] = useSearchParams();
  const isAdmin = useIsAdmin();
  const { data: currentUser } = useCurrentUser();
  const hasTenantGovernance = Object.values(
    currentUser?.tenant_capabilities ?? {},
  ).some(
    (caps) =>
      caps.includes(CAP_SETTINGS_MANAGE) ||
      caps.includes(CAP_MEMBERS_MANAGE) ||
      caps.includes(CAP_BREAK_GLASS_APPROVE),
  );
  const activeTab = resolveSettingsTab(searchParams.get("tab"), {
    isAdmin,
    hasTenantGovernance,
  });
  const setActiveTab = (next: Tab) => {
    const nextParams = new URLSearchParams(searchParams);
    if (next === "general") nextParams.delete("tab");
    else nextParams.set("tab", next);
    setSearchParams(nextParams, { replace: true });
  };
  const tabs = [
    ...TABS,
    ...(isAdmin
      ? [{ key: "kernel" as const, labelKey: "settings.tabKernel" as const }]
      : []),
    ...(isAdmin || hasTenantGovernance
      ? [{ key: "access" as const, labelKey: "settings.tabAccess" as const }]
      : []),
  ];

  const { data: user, isLoading } = useQuery<User>({
    queryKey: ["user", storedUser?.id],
    queryFn: () => apiClient<User>(`/user/${storedUser?.id}`),
    enabled: !!storedUser?.id && !!token,
  });

  return (
    <div className={PAGE_CONTAINER}>
      <PageHeader
        title={t("page.settings")}
        description={t("settings.pageDesc")}
      />

      <Tabs
        ariaLabel={t("settings.groups")}
        value={activeTab}
        onChange={setActiveTab}
        items={tabs.map((tab) => ({ key: tab.key, label: t(tab.labelKey) }))}
      />

      {isLoading || !user ? (
        <div className="a-card px-4 py-10 text-center text-[--text-sm] text-ink-subtle">
          {t("settings.loadingAccount")}
        </div>
      ) : activeTab === "general" ? (
        <PreferencesPanel key={user.id} user={user} />
      ) : activeTab === "agent" ? (
        <AgentPolicyPanel />
      ) : activeTab === "quota" ? (
        <QuotaPanel key={user.id} user={user} />
      ) : activeTab === "devices" ? (
        <div className="space-y-4">
          <MobileDevicesPanel key={user.id} />
          <DeviceCapabilityPanel />
        </div>
      ) : activeTab === "offline" ? (
        <OfflinePanel />
      ) : activeTab === "share" ? (
        <div className="space-y-4">
          <ShareContractsPanel />
          <PaosEvalPanel />
        </div>
      ) : activeTab === "kernel" ? (
        <KernelPanel />
      ) : (
        <div className="space-y-4">
          <TenantRolesPanel />
          <TenantRootPolicyPanel />
          <BreakGlassPanel />
        </div>
      )}
    </div>
  );
}
