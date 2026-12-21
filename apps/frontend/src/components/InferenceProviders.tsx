// src/components/InferenceProviders.tsx
// 「模型 Provider 接入」面板：新增/编辑/删除 OpenAI 兼容的远程 Provider，测试连接，看近 7 天用量。
// 状态边界：密钥只写不读 —— 表单里永远是空输入框，卡片只显示后端返回的后 4 位掩码。
import { useState } from "react";
import {
  OPENCODE_GO_BASE_URL,
  type GoUsageMeter,
  type ProviderBody,
  type ProviderInfo,
  type ProviderKind,
  type ProviderTestResult,
} from "../api/inference";
import {
  EditIcon,
  KeyIcon,
  PlusIcon,
  RefreshIcon,
  TrashIcon,
} from "./icons";
import {
  EmptyState,
  Modal,
  Panel,
  Select,
  StatusBadge,
  TextInput,
  Toggle,
} from "./ui";
import { useConfirm } from "../hooks/useConfirm";
import {
  useCreateProvider,
  useDeleteProvider,
  useInferenceProviders,
  useOpencodeGoUsage,
  useSyncProviderModels,
  useUpdateProvider,
  useUsageSummary,
} from "../hooks/queries";
import { useI18n } from "../i18n/context";
import {
  formatCost,
  mergeProviderExtra,
  providerDefaults,
  providerModels,
} from "../utils/inferenceFormat";
import type { MsgKey } from "../i18n";

type FormState = {
  name: string;
  kind: ProviderKind;
  base_url: string;
  api_key: string;
  local: boolean;
  enabled: boolean;
};

const EMPTY: FormState = {
  name: "",
  kind: "openai_compatible",
  base_url: "",
  api_key: "",
  local: false,
  enabled: true,
};

const ROLE_TEXT: Record<string, string> = {
  llm: "LLM",
  build: "Build",
  embedding: "Embedding",
  rerank: "Rerank",
};

function kindLabel(kind: ProviderKind, t: (k: MsgKey) => string): string {
  if (kind === "xinference") return t("admin.inference.providerKindXinference");
  if (kind === "opencode_go") return t("admin.inference.providerKindOpenCodeGo");
  return t("admin.inference.providerKindOpenAI");
}

/** OpenCode Go 订阅额度（rolling / weekly / monthly）：只有 Go 类型 Provider 会渲染。 */
function GoUsageLine({ providerId }: { providerId: number }) {
  const { t } = useI18n();
  const usageQuery = useOpencodeGoUsage(providerId);
  if (!usageQuery.data?.ok || !usageQuery.data.usage) return null;
  const u = usageQuery.data.usage;
  const meters: [string, GoUsageMeter | undefined][] = [
    [t("admin.inference.goUsageRolling"), u.rolling],
    [t("admin.inference.goUsageWeekly"), u.weekly],
    [t("admin.inference.goUsageMonthly"), u.monthly],
  ];
  const present = meters.filter(([, m]) => Boolean(m));
  if (present.length === 0) return null;
  const limited = present.some(([, m]) => m?.status === "rate-limited");
  return (
    <p
      className={`text-[11px] ${limited ? "text-warning" : "text-ink-subtle"}`}
      title={present
        .map(([label, m]) => `${label}: ${new Date(m!.resetsAt).toLocaleString()}`)
        .join("\n")}
    >
      {t("admin.inference.goUsageTitle")}:{" "}
      {present
        .map(([label, m]) => `${label} ${m!.percent}%`)
        .join(" · ")}
      {limited ? ` · ${t("admin.inference.goUsageRateLimited")}` : ""}
    </p>
  );
}

export function InferenceProviders() {
  const { t } = useI18n();
  const confirm = useConfirm();
  const providers = useInferenceProviders();
  const create = useCreateProvider();
  const update = useUpdateProvider();
  const remove = useDeleteProvider();
  const syncModels = useSyncProviderModels();
  // 这个面板只在远端模式渲染；只汇总远端 Provider 的台账，不混入本地 Xinference 记录。
  const usage = useUsageSummary(7, "remote");

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<ProviderInfo | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY);
  const [defaults, setDefaults] = useState({
    llm: "",
    build: "",
    embedding: "",
    rerank: "",
  });
  const [results, setResults] = useState<
    Record<number, ProviderTestResult | Error | "loading">
  >({});

  const rows = providers.data ?? [];
  const saving = create.isPending || update.isPending;
  const liveEditing = editing
    ? (rows.find((p) => p.id === editing.id) ?? editing)
    : null;
  const modalModels = providerModels(liveEditing);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY);
    setDefaults({ llm: "", build: "", embedding: "", rerank: "" });
    setFormOpen(true);
  };

  const openEdit = (p: ProviderInfo) => {
    setEditing(p);
    setForm({
      name: p.name,
      kind: p.kind,
      base_url: p.base_url,
      api_key: "",
      local: Boolean(p.extra?.local),
      enabled: p.enabled,
    });
    const d = providerDefaults(p);
    setDefaults({
      llm: d.llm ?? "",
      build: d.build ?? "",
      embedding: d.embedding ?? "",
      rerank: d.rerank ?? "",
    });
    setFormOpen(true);
  };

  const submit = () => {
    if (editing) {
      const currentExtra = liveEditing?.extra ?? editing.extra;
      const extra: Record<string, unknown> = {
        ...mergeProviderExtra(currentExtra, form.kind === "opencode_go" ? false : form.local),
        defaults: {
          llm: defaults.llm,
          build: defaults.build,
          embedding: defaults.embedding,
          rerank: defaults.rerank,
        },
      };
      const body: Partial<ProviderBody> = {
        name: form.name,
        base_url:
          form.kind === "xinference"
            ? ""
            : form.kind === "opencode_go"
              ? OPENCODE_GO_BASE_URL
              : form.base_url,
        extra,
        enabled: form.enabled,
      };
      if (form.api_key.trim()) body.api_key = form.api_key.trim();
      update.mutate(
        { id: editing.id, body },
        { onSuccess: () => setFormOpen(false) },
      );
    } else {
      const body: ProviderBody = {
        name: form.name,
        kind: form.kind,
        base_url:
          form.kind === "xinference"
            ? ""
            : form.kind === "opencode_go"
              ? OPENCODE_GO_BASE_URL
              : form.base_url,
        api_key: form.api_key.trim(),
        extra: { local: form.kind === "opencode_go" ? false : form.local },
        enabled: form.enabled,
      };
      create.mutate(body, {
        onSuccess: (data: unknown) => {
          setFormOpen(false);
          const created = data as ProviderInfo | undefined;
          if (created && created.kind !== "xinference") {
            // 新建成功后立刻测试连接并拉取模型保存，省掉让用户手写模型名
            void runTest(created.id);
          }
        },
      });
    }
  };

  const runTest = (id: number) => {
    setResults((prev) => ({ ...prev, [id]: "loading" }));
    syncModels
      .mutateAsync(id)
      .then((res) => setResults((prev) => ({ ...prev, [id]: res.result })))
      .catch((err) => setResults((prev) => ({ ...prev, [id]: err })));
  };

  const askDelete = async (p: ProviderInfo) => {
    const ok = await confirm({
      title: t("admin.inference.providerDeleteTitle", { name: p.name }),
      message: t("admin.inference.providerDeleteMessage"),
      confirmLabel: t("admin.inference.providerDelete"),
      cancelLabel: t("admin.inference.providerCancel"),
      tone: "danger",
    });
    if (ok) remove.mutate(p.id);
  };

  const usageItems = usage.data?.items ?? [];
  const usageCurrency = usage.data?.currency ?? "USD";
  const usageTotals = usage.data?.totals;
  const totalsCost =
    usageTotals && usageTotals.priced_requests > 0
      ? formatCost(usageTotals.cost, usageCurrency)
      : "—";

  return (
    <>
      <Panel
        title={t("admin.inference.providerTitle")}
        description={t("admin.inference.providerDesc")}
        actions={
          <button type="button" className="a-btn a-btn-outline" onClick={openCreate}>
            <PlusIcon className="h-3.5 w-3.5" aria-hidden />
            {t("admin.inference.providerAdd")}
          </button>
        }
        bodyClass="divide-y divide-line-subtle"
      >
        {rows.length === 0 ? (
          <div className="px-4 py-4">
            <EmptyState
              icon={KeyIcon}
              title={t("admin.inference.providerEmpty")}
              description={t("admin.inference.providerEmptyDesc")}
            />
          </div>
        ) : (
          rows.map((p) => {
            const res = results[p.id];
            const testing = res === "loading";
            return (
              <div key={p.id} className="flex flex-col gap-2 px-4 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <div className="min-w-0 flex-1">
                    <p className="flex flex-wrap items-center gap-1.5 text-[--text-sm] font-medium text-ink">
                      <span className="truncate">{p.name}</span>
                      <StatusBadge
                        tone={
                          p.kind === "xinference"
                            ? "neutral"
                            : p.kind === "opencode_go"
                              ? "success"
                              : "accent"
                        }
                      >
                        {kindLabel(p.kind, t)}
                      </StatusBadge>
                      {!p.enabled && (
                        <StatusBadge tone="warning">
                          {t("admin.inference.providerDisabled")}
                        </StatusBadge>
                      )}
                    </p>
                    <p className="mt-0.5 truncate text-[11px] text-ink-subtle" title={p.base_url}>
                      {p.base_url || "—"} ·{" "}
                      {p.has_key
                        ? t("admin.inference.providerKeySet", { hint: p.credential_hint || "…" })
                        : t("admin.inference.providerKeyNone")}
                      {providerModels(p).length > 0
                        ? ` · ${t("admin.inference.providerModelsSaved", {
                            n: providerModels(p).length,
                          })}`
                        : ""}
                      {p.bound_roles.length > 0
                        ? ` · ${t("admin.inference.providerBoundTo", {
                            roles: p.bound_roles.map((r) => ROLE_TEXT[r] ?? r).join(" / "),
                          })}`
                        : ""}
                    </p>
                  </div>
                  <Toggle
                    checked={p.enabled}
                    disabled={update.isPending}
                    label={t("admin.inference.providerEnabled")}
                    onChange={(v) =>
                      update.mutate({ id: p.id, body: { enabled: v } })
                    }
                  />
                  <button
                    type="button"
                    className="a-btn a-btn-outline !py-1"
                    disabled={testing}
                    onClick={() => runTest(p.id)}
                  >
                    <RefreshIcon className="h-3.5 w-3.5" aria-hidden />
                    {testing
                      ? t("admin.inference.providerTesting")
                      : t("admin.inference.providerTest")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-outline !py-1"
                    onClick={() => openEdit(p)}
                    title={t("admin.inference.providerEdit")}
                  >
                    <EditIcon className="h-3.5 w-3.5" aria-hidden />
                    {t("admin.inference.providerEdit")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-outline !py-1"
                    onClick={() => void askDelete(p)}
                    disabled={remove.isPending}
                    title={t("admin.inference.providerDelete")}
                  >
                    <TrashIcon className="h-3.5 w-3.5" aria-hidden />
                  </button>
                </div>
                {res && res !== "loading" && (
                  <p
                    className={`text-[11px] ${
                      res instanceof Error || !res.ok ? "text-danger" : "text-ink-subtle"
                    }`}
                  >
                    {res instanceof Error
                      ? t("admin.inference.providerTestFail", { detail: res.message })
                      : res.ok
                        ? t("admin.inference.providerTestOk", {
                            detail: res.detail,
                            ms: res.latency_ms,
                          })
                        : t("admin.inference.providerTestFail", { detail: res.detail })}
                  </p>
                )}
                {p.kind === "opencode_go" && <GoUsageLine providerId={p.id} />}
              </div>
            );
          })
        )}
      </Panel>

      <Panel
        title={t("admin.inference.usageTitle")}
        description={t("admin.inference.usageDesc")}
        bodyClass="divide-y divide-line-subtle"
      >
        {usageItems.length === 0 ? (
          <div className="px-4 py-4">
            <EmptyState
              title={t("admin.inference.usageEmpty")}
              description={t("admin.inference.usageEmptyDesc")}
            />
          </div>
        ) : (
          usageItems.map((u) => (
            <div
              key={`${u.role}:${u.provider_id}:${u.model}`}
              className="flex flex-wrap items-center gap-3 px-4 py-2.5 text-[11px] text-ink-subtle"
            >
              <span className="min-w-0 flex-1 truncate text-[--text-sm] text-ink">
                {ROLE_TEXT[u.role] ?? u.role} · {u.model}
              </span>
              <span>
                {t("admin.inference.usageRequests")}: {u.requests}
              </span>
              <span>
                {t("admin.inference.usageErrors")}: {u.errors}
              </span>
              <span>
                {t("admin.inference.usageTokens")}: {u.input_tokens} / {u.output_tokens}
              </span>
              <span className="tnum">
                {t("admin.inference.usageCost")}:{" "}
                {u.cost_status === "unpriced" ? (
                  <span className="text-warning">
                    {t("admin.inference.usageCostUnpriced")}
                  </span>
                ) : (
                  <>
                    {formatCost(u.cost, usageCurrency)}
                    {u.cost_status === "missing_usage" && (
                      <span className="ml-1 text-warning">
                        (
                        {u.missing_requests > 0
                          ? t("admin.inference.usageCostMissingCount", {
                              n: u.missing_requests,
                            })
                          : t("admin.inference.usageCostMissing")}
                        )
                      </span>
                    )}
                  </>
                )}
              </span>
              <span>
                {t("admin.inference.usageLatency")}:{" "}
                {u.avg_latency_ms != null ? `${u.avg_latency_ms} ms` : "—"}
              </span>
            </div>
          ))
        )}
        {usageItems.length > 0 && usageTotals && (
          <div className="flex flex-wrap items-center gap-3 bg-surface-sunken/50 px-4 py-2.5 text-[11px] text-ink-subtle">
            <span className="min-w-0 flex-1 font-medium text-ink">
              {t("admin.inference.usageTotals")}
            </span>
            <span className="tnum">
              {t("admin.inference.usageCost")}: {totalsCost}
            </span>
            <span>
              {t("admin.inference.usageRequests")}: {usageTotals.requests}
            </span>
            {(usageTotals.unpriced_requests > 0 ||
              usageTotals.missing_usage_requests > 0) && (
              <span className="text-warning">
                {t("admin.inference.usageTotalsPartial", {
                  unpriced: usageTotals.unpriced_requests,
                  missing: usageTotals.missing_usage_requests,
                })}
              </span>
            )}
          </div>
        )}
      </Panel>

      <Modal
        open={formOpen}
        onClose={() => setFormOpen(false)}
        title={editing ? t("admin.inference.providerEdit") : t("admin.inference.providerAdd")}
        width="max-w-lg"
        footer={
          <div className="flex justify-end gap-2">
            <button
              type="button"
              className="a-btn a-btn-outline"
              onClick={() => setFormOpen(false)}
            >
              {t("admin.inference.providerCancel")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-primary"
              disabled={saving || !form.name.trim()}
              onClick={submit}
            >
              {editing ? t("admin.inference.providerSave") : t("admin.inference.providerCreate")}
            </button>
          </div>
        }
      >
        <div className="flex flex-col gap-3">
          <TextInput
            label={t("admin.inference.providerName")}
            value={form.name}
            onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
            placeholder="DeepSeek"
          />
          {!editing && (
            <Select
              label={t("admin.inference.providerKind")}
              value={form.kind}
              options={[
                { value: "opencode_go", label: t("admin.inference.providerKindOpenCodeGo") },
                { value: "openai_compatible", label: t("admin.inference.providerKindOpenAI") },
                { value: "xinference", label: t("admin.inference.providerKindXinference") },
              ]}
              onChange={(v) => setForm((f) => ({ ...f, kind: v as ProviderKind }))}
            />
          )}
          {form.kind === "opencode_go" && (
            <div className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken p-3 text-[11px] leading-relaxed text-ink-subtle">
              <p className="text-[--text-sm] font-medium text-ink">
                {t("admin.inference.providerKindOpenCodeGo")}
              </p>
              <p className="mt-1 break-all font-mono text-ink-muted">
                {OPENCODE_GO_BASE_URL}
              </p>
              <p className="mt-1">{t("admin.inference.providerOpenCodeGoHint")}</p>
            </div>
          )}
          {form.kind !== "xinference" && (
            <>
              {form.kind === "openai_compatible" && (
                <TextInput
                  label={t("admin.inference.providerBaseUrl")}
                  hint={t("admin.inference.providerBaseUrlHint")}
                  value={form.base_url}
                  onChange={(e) => setForm((f) => ({ ...f, base_url: e.target.value }))}
                  placeholder="https://api.deepseek.com/v1"
                />
              )}
              <TextInput
                label={t("admin.inference.providerKey")}
                hint={
                  editing
                    ? t("admin.inference.providerKeyKeepHint")
                    : form.kind === "opencode_go"
                      ? t("admin.inference.providerOpenCodeGoKeyHint")
                      : t("admin.inference.providerKeyHint")
                }
                type="password"
                autoComplete="off"
                value={form.api_key}
                onChange={(e) => setForm((f) => ({ ...f, api_key: e.target.value }))}
              />
              {editing && liveEditing && (
                <div className="rounded-[--radius-md] border border-line-subtle p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-[--text-sm] font-medium text-ink">
                      {t("admin.inference.providerModelsSaved", { n: modalModels.length })}
                    </p>
                    <button
                      type="button"
                      className="a-btn a-btn-outline !py-1"
                      disabled={results[editing.id] === "loading"}
                      onClick={() => runTest(editing.id)}
                    >
                      <RefreshIcon className="h-3.5 w-3.5" aria-hidden />
                      {results[editing.id] === "loading"
                        ? t("admin.inference.providerTesting")
                        : t("admin.inference.providerSync")}
                    </button>
                  </div>
                  {modalModels.length === 0 ? (
                    <p className="mt-1 text-[11px] text-ink-subtle">
                      {t("admin.inference.providerNoModels")}
                    </p>
                  ) : (
                    <>
                      <p className="mt-2 text-[11px] text-ink-subtle">
                        {t("admin.inference.providerDefaultTitle")}
                      </p>
                      <div className="mt-2 grid gap-2 sm:grid-cols-2">
                        <Select
                          label={t("admin.inference.providerDefaultLlm")}
                          value={defaults.llm || null}
                          placeholder={t("admin.inference.providerDefaultUnset")}
                          options={modalModels.map((m) => ({ value: m, label: m }))}
                          onChange={(v) =>
                            setDefaults((d) => ({ ...d, llm: String(v ?? "") }))
                          }
                        />
                        <Select
                          label={t("admin.inference.providerDefaultBuild")}
                          value={defaults.build || null}
                          placeholder={t("admin.inference.providerDefaultUnset")}
                          options={modalModels.map((m) => ({ value: m, label: m }))}
                          onChange={(v) =>
                            setDefaults((d) => ({ ...d, build: String(v ?? "") }))
                          }
                        />
                        <Select
                          label={t("admin.inference.providerDefaultEmbedding")}
                          value={defaults.embedding || null}
                          placeholder={t("admin.inference.providerDefaultUnset")}
                          options={modalModels.map((m) => ({ value: m, label: m }))}
                          onChange={(v) =>
                            setDefaults((d) => ({ ...d, embedding: String(v ?? "") }))
                          }
                        />
                        <Select
                          label={t("admin.inference.providerDefaultRerank")}
                          value={defaults.rerank || null}
                          placeholder={t("admin.inference.providerDefaultUnset")}
                          options={modalModels.map((m) => ({ value: m, label: m }))}
                          onChange={(v) =>
                            setDefaults((d) => ({ ...d, rerank: String(v ?? "") }))
                          }
                        />
                      </div>
                    </>
                  )}
                </div>
              )}
              {form.kind === "openai_compatible" && (
                <label className="flex items-start gap-2 text-[11px] text-ink-subtle">
                  <input
                    type="checkbox"
                    checked={form.local}
                    onChange={(e) => setForm((f) => ({ ...f, local: e.target.checked }))}
                  />
                  <span>
                    <span className="block text-ink">{t("admin.inference.providerLocal")}</span>
                    {t("admin.inference.providerLocalHint")}
                  </span>
                </label>
              )}
            </>
          )}
        </div>
      </Modal>
    </>
  );
}
