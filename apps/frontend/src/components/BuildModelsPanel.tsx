// src/components/BuildModelsPanel.tsx
// 模型推理页的「Build 可用模型与默认模型」管理：选可用模型、设默认、给每个模型配变体（variant）。
// 输入框（Build 页）只读取这里配置好的目录；模型推理页是「能用哪些模型 / 默认哪个」的唯一设置入口。
import { useMemo, useState } from "react";
import type {
  BuildCatalogResponse,
  InferenceMode,
  ProviderInfo,
  RunningModel,
} from "../api/inference";
import type { BuildVariant } from "../api/build";
import { useBuildCatalog, useSaveBuildCatalog } from "../hooks/queries";
import { useConfirm } from "../hooks/useConfirm";
import { useI18n } from "../i18n/context";
import {
  isDegradedBuildProvider,
  modelsForRole,
  providerModels,
  uidOf,
} from "../utils/inferenceFormat";
import { ErrorState, Panel, Select, StatusBadge, TextInput } from "./ui";
import { PlusIcon, Spinner, TrashIcon } from "./icons";

interface DraftVariant {
  id: string;
  reasoning_effort: string;
  bodyText: string;
}

interface DraftModel {
  provider_id: number | null;
  provider_name: string;
  model: string;
  name: string;
  degraded: boolean;
  variants: DraftVariant[];
  default_variant: string;
}

interface Draft {
  models: DraftModel[];
  defaultModel: string;
}

interface Candidate {
  key: string;
  provider_id: number | null;
  provider_name: string;
  model: string;
  name: string;
  degraded: boolean;
}

const EFFORT_CHOICES = ["", "none", "minimal", "low", "medium", "high", "max"] as const;
const VARIANT_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$/;

function initialDraft(data: BuildCatalogResponse): Draft {
  const primaryModel =
    data.models.find((item) => item.is_primary)?.model ||
    data.models.find((item) => item.id === data.default_model)?.model ||
    "";
  const models: DraftModel[] = data.models.map((item) => ({
    provider_id: item.provider_id,
    provider_name: item.provider_name,
    model: item.model || item.id,
    name: item.name || item.id,
    degraded: Boolean(item.degraded),
    variants: (item.variants ?? []).map((variant) => ({
      id: variant.id,
      reasoning_effort: variant.reasoning_effort ?? "",
      bodyText:
        variant.body && Object.keys(variant.body).length
          ? JSON.stringify(variant.body)
          : "",
    })),
    default_variant: item.default_variant || "",
  }));
  const fallbackDefault = data.default_model || primaryModel || models[0]?.model || "";
  return { models, defaultModel: fallbackDefault };
}

function draftSignature(data: BuildCatalogResponse): string {
  return JSON.stringify({
    default_model: data.default_model,
    models: data.models.map((item) => [
      item.provider_id,
      item.model || item.id,
      item.is_primary,
      item.default_variant,
      (item.variants ?? []).map((variant) => [
        variant.id,
        variant.reasoning_effort ?? "",
        variant.body ?? null,
      ]),
    ]),
  });
}

function variantSummary(variant: DraftVariant): string {
  const bits: string[] = [variant.id];
  if (variant.reasoning_effort) bits.push(variant.reasoning_effort);
  if (variant.bodyText.trim()) bits.push("{…}");
  return bits.join(" · ");
}

function toPayloadVariant(variant: DraftVariant): BuildVariant {
  const out: BuildVariant = { id: variant.id };
  if (variant.reasoning_effort) out.reasoning_effort = variant.reasoning_effort;
  if (variant.bodyText.trim()) {
    out.body = JSON.parse(variant.bodyText) as Record<string, unknown>;
  }
  return out;
}

function ModelRow({
  model,
  isDefault,
  canRemove,
  onChange,
  onSetDefault,
  onRemove,
  busy,
}: {
  model: DraftModel;
  isDefault: boolean;
  canRemove: boolean;
  onChange: (next: DraftModel) => void;
  onSetDefault: () => void;
  onRemove: () => void;
  busy: boolean;
}) {
  const { t } = useI18n();
  const [variantId, setVariantId] = useState("");
  const [effort, setEffort] = useState("");
  const [bodyText, setBodyText] = useState("");
  const [variantError, setVariantError] = useState("");

  const effortChoices = EFFORT_CHOICES.includes(
    effort as (typeof EFFORT_CHOICES)[number],
  )
    ? [...EFFORT_CHOICES]
    : [effort, ...EFFORT_CHOICES];

  const addVariant = () => {
    const id = variantId.trim();
    if (!VARIANT_ID_RE.test(id)) {
      setVariantError(t("admin.inference.buildCatalogVariantInvalidId"));
      return;
    }
    if (model.variants.some((item) => item.id === id)) {
      setVariantError(t("admin.inference.buildCatalogVariantDup"));
      return;
    }
    let normalizedBody = "";
    if (bodyText.trim()) {
      try {
        const parsed: unknown = JSON.parse(bodyText);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error("not object");
        }
        normalizedBody = JSON.stringify(parsed);
      } catch {
        setVariantError(t("admin.inference.buildCatalogVariantBadBody"));
        return;
      }
    }
    setVariantError("");
    onChange({
      ...model,
      variants: [...model.variants, { id, reasoning_effort: effort, bodyText: normalizedBody }],
      default_variant:
        model.default_variant || (model.variants.length === 0 ? id : model.default_variant),
    });
    setVariantId("");
    setEffort("");
    setBodyText("");
  };

  const removeVariant = (id: string) => {
    onChange({
      ...model,
      variants: model.variants.filter((item) => item.id !== id),
      default_variant: model.default_variant === id ? "" : model.default_variant,
    });
  };

  return (
    <div className="rounded-[--radius-lg] border border-line-subtle bg-surface px-3 py-3">
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <p className="truncate text-[--text-sm] font-medium text-ink" title={model.name}>
              {model.name || model.model}
            </p>
            {model.name && model.name !== model.model && (
              <span className="truncate font-mono text-[11px] text-ink-subtle" title={model.model}>
                {model.model}
              </span>
            )}
            {model.provider_name && (
              <StatusBadge tone="neutral">{model.provider_name}</StatusBadge>
            )}
            {isDefault && (
              <StatusBadge tone="accent">
                {t("admin.inference.buildCatalogDefaultBadge")}
              </StatusBadge>
            )}
            {model.degraded && (
              <StatusBadge tone="warning" title={t("admin.inference.degradedHint")}>
                {t("admin.inference.degradedBadge")}
              </StatusBadge>
            )}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {!isDefault && (
            <button
              type="button"
              className="a-btn a-btn-outline !py-1"
              disabled={busy}
              onClick={onSetDefault}
            >
              {t("admin.inference.buildCatalogSetDefault")}
            </button>
          )}
          <button
            type="button"
            className="a-btn a-btn-ghost !px-2 !py-1 text-danger"
            disabled={busy || !canRemove}
            title={canRemove ? undefined : t("admin.inference.buildCatalogOnlyOne")}
            onClick={onRemove}
          >
            <TrashIcon className="h-3.5 w-3.5" aria-hidden />
            {t("admin.inference.buildCatalogRemove")}
          </button>
        </div>
      </div>

      <div className="mt-3 rounded-[--radius-md] border border-line-subtle bg-surface-sunken/40 px-3 py-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-[11px] font-medium text-ink-muted">
            {t("admin.inference.buildCatalogVariants")}
          </p>
          <div className="flex items-center gap-1.5">
            <span className="text-[11px] text-ink-subtle">
              {t("admin.inference.buildCatalogDefaultVariant")}
            </span>
            <Select
              aria-label={t("admin.inference.buildCatalogDefaultVariant")}
              value={model.default_variant}
              disabled={busy || model.variants.length === 0}
              onChange={(value) => onChange({ ...model, default_variant: String(value) })}
              className="!w-40"
              options={[
                { value: "", label: t("admin.inference.buildCatalogNoDefaultVariant") },
                ...model.variants.map((variant) => ({
                  value: variant.id,
                  label: variant.id,
                })),
              ]}
            />
          </div>
        </div>

        {model.variants.length > 0 ? (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {model.variants.map((variant) => (
              <span
                key={variant.id}
                className="inline-flex items-center gap-1 rounded-full border border-line bg-surface px-2 py-0.5 font-mono text-[10px] text-ink-muted"
              >
                {variantSummary(variant)}
                <button
                  type="button"
                  aria-label={`${t("admin.inference.buildCatalogRemove")} ${variant.id}`}
                  disabled={busy}
                  onClick={() => removeVariant(variant.id)}
                  className="text-ink-subtle transition-colors hover:text-danger disabled:opacity-40"
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        ) : (
          <p className="mt-1.5 text-[11px] text-ink-subtle">
            {t("admin.inference.buildCatalogNoVariants")}
          </p>
        )}

        <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
          <TextInput
            aria-label={t("admin.inference.buildCatalogVariantId")}
            placeholder={t("admin.inference.buildCatalogVariantId")}
            value={variantId}
            maxLength={32}
            disabled={busy}
            onChange={(event) => setVariantId(event.target.value)}
            className="!w-32 !py-1 !text-[11px]"
          />
          <Select
            aria-label={t("admin.inference.buildCatalogVariantEffort")}
            value={effort}
            disabled={busy}
            onChange={(value) => setEffort(String(value))}
            className="!w-28"
            options={effortChoices.map((value) => ({
              value,
              label: value || t("admin.inference.buildCatalogVariantEffortNone"),
            }))}
          />
          <TextInput
            aria-label={t("admin.inference.buildCatalogVariantBody")}
            placeholder={t("admin.inference.buildCatalogVariantBody")}
            value={bodyText}
            disabled={busy}
            onChange={(event) => setBodyText(event.target.value)}
            className="min-w-[10rem] flex-1 !py-1 font-mono !text-[11px]"
          />
          <button
            type="button"
            className="a-btn a-btn-outline !py-1"
            disabled={busy}
            onClick={addVariant}
          >
            <PlusIcon className="h-3 w-3" aria-hidden />
            {t("admin.inference.buildCatalogAddVariant")}
          </button>
        </div>
        {variantError && (
          <p className="mt-1.5 text-[11px] text-danger">{variantError}</p>
        )}
      </div>
    </div>
  );
}

function BuildModelsEditor({
  data,
  mode,
  providers,
  runningModels,
}: {
  data: BuildCatalogResponse;
  mode: InferenceMode;
  providers: ProviderInfo[];
  runningModels: RunningModel[];
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const save = useSaveBuildCatalog();
  const initial = useMemo(() => initialDraft(data), [data]);
  const [draft, setDraft] = useState<Draft>(() => initialDraft(data));
  const [pick, setPick] = useState("");

  const candidates = useMemo<Candidate[]>(() => {
    const existing = new Set(draft.models.map((item) => item.model));
    if (mode === "local") {
      const localName =
        providers.find((provider) => provider.kind === "xinference")?.name || "Xinference";
      return modelsForRole(runningModels, "build")
        .map((item) => {
          const model = uidOf(item);
          return {
            key: `local:${model}`,
            provider_id: null,
            provider_name: localName,
            model,
            name: item.model_name || model,
            degraded: false,
          };
        })
        .filter((item) => item.model && !existing.has(item.model));
    }
    const rows: Candidate[] = [];
    for (const provider of providers) {
      if (provider.kind === "xinference" || !provider.enabled) continue;
      const degraded = isDegradedBuildProvider("build", provider);
      for (const model of providerModels(provider)) {
        if (existing.has(model)) continue;
        rows.push({
          key: `${provider.id}:${model}`,
          provider_id: provider.id,
          provider_name: provider.name,
          model,
          name: model,
          degraded,
        });
      }
    }
    return rows;
  }, [draft.models, mode, providers, runningModels]);

  const picked = candidates.find((item) => item.key === pick) ?? null;
  const addModel = () => {
    if (!picked) return;
    setDraft((prev) => ({
      models: [
        ...prev.models,
        {
          provider_id: picked.provider_id,
          provider_name: picked.provider_name,
          model: picked.model,
          name: picked.name,
          degraded: picked.degraded,
          variants: [],
          default_variant: "",
        },
      ],
      defaultModel: prev.defaultModel || picked.model,
    }));
    setPick("");
  };

  const updateModel = (model: string, next: DraftModel) =>
    setDraft((prev) => ({
      ...prev,
      models: prev.models.map((item) => (item.model === model ? next : item)),
    }));

  const removeModel = (model: string) =>
    setDraft((prev) => {
      const models = prev.models.filter((item) => item.model !== model);
      return {
        models,
        defaultModel:
          prev.defaultModel === model ? (models[0]?.model ?? "") : prev.defaultModel,
      };
    });

  const dirty = JSON.stringify(draft) !== JSON.stringify(initial);
  const busy = save.isPending;
  const degradedDefault = Boolean(
    draft.models.find((item) => item.model === draft.defaultModel)?.degraded,
  );
  const initialDegraded = Boolean(
    data.models.find((item) => item.model === data.default_model)?.degraded,
  );

  const submit = async () => {
    if (draft.models.length === 0 || !draft.defaultModel) return;
    let acknowledgeDegraded = false;
    if (degradedDefault && !initialDegraded) {
      const ok = await confirm({
        title: t("admin.inference.degradedConfirmTitle"),
        message: t("admin.inference.degradedHint"),
        confirmLabel: t("admin.inference.degradedConfirmLabel"),
        tone: "danger",
      });
      if (!ok) return;
      acknowledgeDegraded = true;
    }
    save.mutate({
      default_model: draft.defaultModel,
      models: draft.models.map((item) => ({
        provider_id: item.provider_id,
        model: item.model,
        name: item.name || item.model,
        variants: item.variants.map(toPayloadVariant),
        default_variant: item.default_variant || "",
      })),
      acknowledge_degraded: acknowledgeDegraded,
    });
  };

  return (
    <Panel
      title={t("admin.inference.buildCatalogTitle")}
      description={t("admin.inference.buildCatalogDesc")}
      bodyClass="divide-y divide-line-subtle"
      footer={
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-[11px] text-ink-subtle">
            {draft.models.length === 0
              ? t("admin.inference.buildCatalogEmpty")
              : t("admin.inference.buildCatalogDefaultHint", {
                  model: draft.defaultModel || "—",
                })}
          </p>
          <button
            type="button"
            className="a-btn a-btn-primary !py-1.5"
            disabled={busy || !dirty || draft.models.length === 0 || !draft.defaultModel}
            onClick={() => void submit()}
          >
            {busy && <Spinner className="h-3.5 w-3.5" />}
            {busy
              ? t("admin.inference.buildCatalogSaving")
              : t("admin.inference.buildCatalogSave")}
          </button>
        </div>
      }
    >
      <div className="px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-[14rem] flex-1">
            <Select
              aria-label={t("admin.inference.buildCatalogPickModel")}
              value={pick}
              placeholder={
                candidates.length > 0
                  ? t("admin.inference.buildCatalogPickPlaceholder")
                  : t("admin.inference.buildCatalogNoCandidates")
              }
              disabled={busy || candidates.length === 0}
              onChange={(value) => setPick(String(value ?? ""))}
              options={candidates.map((item) => ({
                value: item.key,
                label: `${item.model}${item.provider_name ? ` · ${item.provider_name}` : ""}${
                  item.degraded ? ` · ${t("admin.inference.degradedBadge")}` : ""
                }`,
              }))}
            />
          </div>
          <button
            type="button"
            className="a-btn a-btn-outline !py-1.5"
            disabled={busy || !picked}
            onClick={addModel}
          >
            <PlusIcon className="h-3.5 w-3.5" aria-hidden />
            {t("admin.inference.buildCatalogAddModel")}
          </button>
        </div>
      </div>

      {draft.models.length === 0 ? (
        <div className="px-4 py-6 text-center text-[11px] text-ink-subtle">
          {t("admin.inference.buildCatalogEmpty")}
        </div>
      ) : (
        <div className="space-y-2.5 px-4 py-3">
          {draft.models.map((item) => (
            <ModelRow
              key={item.model}
              model={item}
              isDefault={item.model === draft.defaultModel}
              canRemove={draft.models.length > 1}
              busy={busy}
              onChange={(next) => updateModel(item.model, next)}
              onSetDefault={() =>
                setDraft((prev) => ({ ...prev, defaultModel: item.model }))
              }
              onRemove={() => removeModel(item.model)}
            />
          ))}
        </div>
      )}
    </Panel>
  );
}

export function BuildModelsPanel({
  mode,
  providers,
  runningModels,
}: {
  mode: InferenceMode;
  providers: ProviderInfo[];
  runningModels: RunningModel[];
}) {
  const { t } = useI18n();
  const query = useBuildCatalog();
  if (query.isPending && !query.data) {
    return (
      <Panel title={t("admin.inference.buildCatalogTitle")}>
        <div className="px-4 py-8 text-center text-[11px] text-ink-subtle">
          {t("common.loading")}
        </div>
      </Panel>
    );
  }
  if (query.error && !query.data) {
    return (
      <Panel title={t("admin.inference.buildCatalogTitle")}>
        <ErrorState error={query.error} onRetry={() => void query.refetch()} />
      </Panel>
    );
  }
  const data = query.data;
  if (!data) return null;
  return (
    <BuildModelsEditor
      key={draftSignature(data)}
      data={data}
      mode={mode}
      providers={providers}
      runningModels={runningModels}
    />
  );
}
