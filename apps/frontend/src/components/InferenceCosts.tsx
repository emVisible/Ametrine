// src/components/InferenceCosts.tsx
// 推理成本与月度预算面板：预算状态 + 币种/预算表单 + 远端模型单价表。
//
// 口径（与后端 costs.py 一致）：
//   · 单价按每百万 token，单一显示币种；只按当前单价估算，不是账单。
//   · 未配价 / 缺用量必须显式显示，不能渲染成 0 元。
//   · 预算护栏只拦 PA 自动派发（critical/exceeded），手动派发与对话不受影响。
import { useState } from "react";
import type { BudgetLevel, InferencePrice } from "../api/inference";
import { EditIcon, KeyIcon, PlusIcon, TrashIcon } from "./icons";
import { EmptyState, ErrorState, Loading, Panel, Select, StatusBadge, TextInput } from "./ui";
import { useConfirm } from "../hooks/useConfirm";
import {
  useDeletePrice,
  useInferenceCosts,
  useInferenceProviders,
  useUpdateCostSettings,
  useUpsertPrice,
} from "../hooks/queries";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import {
  budgetBarWidth,
  budgetPercentText,
  budgetTone,
  formatCost,
  priceDraftTouched,
} from "../utils/inferenceFormat";

const LEVEL_KEY: Record<BudgetLevel, MsgKey> = {
  disabled: "admin.inference.budgetLevelDisabled",
  ok: "admin.inference.budgetLevelOk",
  warning: "admin.inference.budgetLevelWarning",
  critical: "admin.inference.budgetLevelCritical",
  exceeded: "admin.inference.budgetLevelExceeded",
};

type PriceDraft = {
  providerId: number | null;
  model: string;
  input: string;
  output: string;
  cache: string;
};

const EMPTY_DRAFT: PriceDraft = {
  providerId: null,
  model: "",
  input: "",
  output: "",
  cache: "",
};

/** 非负数字文本；空串/非法/负数/Infinity 返回 null（空串是否允许由调用方判）。 */
function parseNonNegative(text: string): number | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  if (!Number.isFinite(n) || n < 0) return null;
  return n;
}

export function InferenceCosts() {
  const { t } = useI18n();
  const confirm = useConfirm();
  const costs = useInferenceCosts();
  const providers = useInferenceProviders();
  const updateSettings = useUpdateCostSettings();
  const upsertPrice = useUpsertPrice();
  const deletePrice = useDeletePrice();

  const [currencyDraft, setCurrencyDraft] = useState<string | null>(null);
  const [budgetDraft, setBudgetDraft] = useState<string | null>(null);
  const [draft, setDraft] = useState<PriceDraft>(EMPTY_DRAFT);

  const config = costs.data;
  const budget = config?.budget;
  const currency = config?.currency ?? "USD";
  const budgetCurrency = budget?.currency ?? currency;
  const prices = config?.prices ?? [];
  const remoteProviders = (providers.data ?? []).filter((p) => p.kind !== "xinference");

  const currencyValue = currencyDraft ?? config?.currency ?? "USD";
  const budgetValue =
    budgetDraft ??
    (config?.monthly_budget != null ? String(config.monthly_budget) : "");

  const currencyValid = /^[A-Za-z]{3}$/.test(currencyValue.trim());
  const budgetText = budgetValue.trim();
  const budgetNum = budgetText === "" ? null : Number(budgetText);
  const budgetValid =
    budgetText === "" ||
    (budgetNum != null && Number.isFinite(budgetNum) && budgetNum > 0);

  const effectiveProviderId = draft.providerId ?? remoteProviders[0]?.id ?? null;
  const modelName = draft.model.trim();
  const inputNum = parseNonNegative(draft.input);
  const outputNum = parseNonNegative(draft.output);
  const cacheOk = draft.cache.trim() === "" || parseNonNegative(draft.cache) != null;
  const cacheNum = draft.cache.trim() === "" ? null : parseNonNegative(draft.cache);
  const priceValid =
    effectiveProviderId != null &&
    modelName.length > 0 &&
    modelName.length <= 160 &&
    draft.input.trim() !== "" &&
    inputNum != null &&
    draft.output.trim() !== "" &&
    outputNum != null &&
    cacheOk;
  const draftTouched = priceDraftTouched(draft);
  const isEditingExisting = prices.some(
    (p) => p.provider_id === effectiveProviderId && p.model === modelName,
  );

  if (costs.isPending && !config) {
    return (
      <Panel title={t("admin.inference.costsTitle")} description={t("admin.inference.costsDesc")}>
        <Loading />
      </Panel>
    );
  }
  if (costs.error && !config) {
    return (
      <Panel title={t("admin.inference.costsTitle")} description={t("admin.inference.costsDesc")}>
        <ErrorState error={costs.error} onRetry={() => void costs.refetch()} />
      </Panel>
    );
  }

  const level: BudgetLevel = budget?.level ?? "disabled";
  const tone = budgetTone(level);
  const guardActive = level === "critical" || level === "exceeded";
  const barClass =
    tone === "danger" ? "bg-danger" : tone === "warning" ? "bg-warning" : "bg-accent";

  const saveSettings = () => {
    if (!currencyValid || !budgetValid) return;
    updateSettings.mutate(
      {
        currency: currencyValue.trim().toUpperCase(),
        monthly_budget: budgetText === "" ? null : Number(budgetText),
      },
      {
        onSuccess: () => {
          setCurrencyDraft(null);
          setBudgetDraft(null);
        },
      },
    );
  };

  const resetDraft = () =>
    setDraft({ ...EMPTY_DRAFT, providerId: effectiveProviderId });

  const savePrice = () => {
    if (!priceValid || effectiveProviderId == null || inputNum == null || outputNum == null) {
      return;
    }
    upsertPrice.mutate(
      {
        provider_id: effectiveProviderId,
        model: modelName,
        input_price: inputNum,
        output_price: outputNum,
        cache_read_price: cacheNum,
      },
      { onSuccess: resetDraft },
    );
  };

  const startEdit = (p: InferencePrice) => {
    setDraft({
      providerId: p.provider_id,
      model: p.model,
      input: String(p.input_price),
      output: String(p.output_price),
      cache: p.cache_read_price != null ? String(p.cache_read_price) : "",
    });
  };

  const askDelete = async (p: InferencePrice) => {
    const ok = await confirm({
      title: t("admin.inference.priceDeleteTitle"),
      message: t("admin.inference.priceDeleteMessage", {
        provider: p.provider_name,
        model: p.model,
      }),
      confirmLabel: t("admin.inference.priceDeleteConfirm"),
      cancelLabel: t("admin.inference.priceCancel"),
      tone: "danger",
    });
    if (ok) deletePrice.mutate(p.id);
  };

  return (
    <>
      <Panel
        title={t("admin.inference.costsTitle")}
        description={t("admin.inference.costsDesc")}
        bodyClass="divide-y divide-line-subtle"
      >
        <section className="flex flex-col gap-2 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[--text-sm] font-medium text-ink">
              {t("admin.inference.budgetStatus")}
            </span>
            <StatusBadge tone={tone}>{t(LEVEL_KEY[level])}</StatusBadge>
            {budget?.enabled && (
              <span className="text-[11px] text-ink-subtle tnum">
                {budgetPercentText(budget.ratio)}
              </span>
            )}
            {budget?.month_start && (
              <span className="text-[11px] text-ink-subtle">
                {t("admin.inference.budgetMonthStart", { month: budget.month_start })}
              </span>
            )}
          </div>
          {budget && (
            <>
              {budget.enabled && budget.monthly_budget != null ? (
                <div className="flex flex-col gap-1.5">
                  <p className="text-[--text-sm] text-ink tnum">
                    {t("admin.inference.budgetUsed", {
                      used: formatCost(budget.used, budgetCurrency),
                      budget: formatCost(budget.monthly_budget, budgetCurrency),
                    })}
                  </p>
                  <div
                    className="h-1.5 w-full overflow-hidden rounded-full bg-surface-sunken"
                    aria-hidden
                  >
                    <div
                      className={`h-full rounded-full ${barClass}`}
                      style={{ width: `${budgetBarWidth(budget.ratio)}%` }}
                    />
                  </div>
                </div>
              ) : (
                <p className="text-[--text-sm] text-ink tnum">
                  {t("admin.inference.budgetUsedNoBudget", {
                    used: formatCost(budget.used, budgetCurrency),
                  })}
                </p>
              )}
              <p
                className={`text-[11px] ${guardActive ? "text-danger" : "text-ink-subtle"}`}
              >
                {guardActive
                  ? t("admin.inference.budgetGuardActive")
                  : t("admin.inference.budgetGuardHint")}
              </p>
              {budget.partial && (
                <p className="text-[11px] text-warning">
                  {t("admin.inference.budgetPartial", {
                    unpriced: budget.unpriced_requests,
                    missing: budget.missing_usage_requests,
                  })}
                </p>
              )}
            </>
          )}
        </section>

        <section className="flex flex-col gap-3 px-4 py-3">
          <p className="text-[--text-sm] font-medium text-ink">
            {t("admin.inference.settingsTitle")}
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <TextInput
              label={t("admin.inference.settingsCurrency")}
              hint={t("admin.inference.settingsCurrencyHint")}
              error={
                currencyDraft !== null && !currencyValid
                  ? t("admin.inference.settingsCurrencyInvalid")
                  : undefined
              }
              value={currencyValue}
              maxLength={3}
              onChange={(e) => setCurrencyDraft(e.target.value.toUpperCase())}
            />
            <TextInput
              label={t("admin.inference.settingsBudget")}
              hint={t("admin.inference.settingsBudgetHint")}
              error={
                budgetDraft !== null && !budgetValid
                  ? t("admin.inference.settingsBudgetInvalid")
                  : undefined
              }
              value={budgetValue}
              inputMode="decimal"
              placeholder="50"
              onChange={(e) => setBudgetDraft(e.target.value)}
            />
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              className="a-btn a-btn-primary"
              disabled={updateSettings.isPending || !currencyValid || !budgetValid}
              onClick={saveSettings}
            >
              {t("admin.inference.settingsSave")}
            </button>
          </div>
        </section>
      </Panel>

      <Panel
        title={t("admin.inference.pricesTitle")}
        description={t("admin.inference.pricesDesc")}
        bodyClass="divide-y divide-line-subtle"
      >
        <section className="flex flex-col gap-3 px-4 py-3">
          {remoteProviders.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">
              {t("admin.inference.priceNoRemoteProvider")}
            </p>
          ) : (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Select
                  label={t("admin.inference.priceProvider")}
                  value={effectiveProviderId}
                  options={remoteProviders.map((p) => ({ value: p.id, label: p.name }))}
                  onChange={(v) =>
                    setDraft((d) => ({ ...d, providerId: Number(v) }))
                  }
                />
                <TextInput
                  label={t("admin.inference.priceModel")}
                  value={draft.model}
                  maxLength={160}
                  placeholder={t("admin.inference.priceModelPlaceholder")}
                  onChange={(e) => setDraft((d) => ({ ...d, model: e.target.value }))}
                />
                <TextInput
                  label={t("admin.inference.priceInput")}
                  value={draft.input}
                  type="number"
                  min={0}
                  step="any"
                  inputMode="decimal"
                  onChange={(e) => setDraft((d) => ({ ...d, input: e.target.value }))}
                />
                <TextInput
                  label={t("admin.inference.priceOutput")}
                  value={draft.output}
                  type="number"
                  min={0}
                  step="any"
                  inputMode="decimal"
                  onChange={(e) => setDraft((d) => ({ ...d, output: e.target.value }))}
                />
                <TextInput
                  label={t("admin.inference.priceCache")}
                  value={draft.cache}
                  type="number"
                  min={0}
                  step="any"
                  inputMode="decimal"
                  onChange={(e) => setDraft((d) => ({ ...d, cache: e.target.value }))}
                />
              </div>
              {draftTouched && !priceValid && (
                <p className="text-[11px] text-danger">
                  {t(
                    draft.cache.trim() !== "" && !cacheOk
                      ? "admin.inference.priceCacheInvalid"
                      : "admin.inference.priceInvalid",
                  )}
                </p>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="a-btn a-btn-primary"
                  disabled={upsertPrice.isPending || !priceValid}
                  onClick={savePrice}
                >
                  <PlusIcon className="h-3.5 w-3.5" aria-hidden />
                  {isEditingExisting
                    ? t("admin.inference.priceUpdate")
                    : t("admin.inference.priceSave")}
                </button>
                {draftTouched && (
                  <button
                    type="button"
                    className="a-btn a-btn-outline"
                    onClick={resetDraft}
                  >
                    {t("admin.inference.priceCancel")}
                  </button>
                )}
              </div>
            </>
          )}
        </section>

        {prices.length === 0 ? (
          <div className="px-4 py-4">
            <EmptyState
              icon={KeyIcon}
              title={t("admin.inference.priceEmpty")}
              description={t("admin.inference.priceEmptyDesc")}
            />
          </div>
        ) : (
          prices.map((p) => (
            <div
              key={p.id}
              className="flex flex-wrap items-center gap-3 px-4 py-2.5"
            >
              <div className="min-w-0 flex-1">
                <p className="truncate text-[--text-sm] text-ink">
                  {p.provider_name} · {p.model}
                </p>
                <p className="mt-0.5 text-[11px] text-ink-subtle tnum">
                  {t("admin.inference.priceInput")}:{" "}
                  {formatCost(p.input_price, currency)} ·{" "}
                  {t("admin.inference.priceOutput")}:{" "}
                  {formatCost(p.output_price, currency)} ·{" "}
                  {t("admin.inference.priceCacheShort")}:{" "}
                  {p.cache_read_price != null
                    ? formatCost(p.cache_read_price, currency)
                    : t("admin.inference.priceCacheUnset")}
                </p>
              </div>
              <button
                type="button"
                className="a-btn a-btn-outline !py-1"
                onClick={() => startEdit(p)}
                title={t("admin.inference.priceEdit")}
              >
                <EditIcon className="h-3.5 w-3.5" aria-hidden />
                {t("admin.inference.priceEdit")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-outline !py-1"
                onClick={() => void askDelete(p)}
                disabled={deletePrice.isPending}
                title={t("admin.inference.priceDeleteConfirm")}
              >
                <TrashIcon className="h-3.5 w-3.5" aria-hidden />
              </button>
            </div>
          ))
        )}
      </Panel>
    </>
  );
}
