import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { paAPI, type PaTaskTemplate } from "../../api/pa";
import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import { useConfirm } from "../../hooks/useConfirm";
import { ErrorNotice } from "../chat";
import { Modal, Select, TextArea, TextInput } from "../ui";
import { PA_DELIVERY_PRESETS, PA_DISPATCH_MODES, type PaDispatchMode } from "../../utils/pa";
import { templateDisplayName } from "../../utils/templates";

interface TemplateDraft {
  id: string | null;
  name: string;
  instructions: string;
  acceptanceText: string;
  dispatchMode: PaDispatchMode;
  deliverablePreset: string;
}

const EMPTY_DRAFT: TemplateDraft = {
  id: null,
  name: "",
  instructions: "",
  acceptanceText: "",
  dispatchMode: "auto",
  deliverablePreset: "",
};

export function TaskTemplateDialog({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<TemplateDraft>(EMPTY_DRAFT);
  const [formError, setFormError] = useState<string | null>(null);
  const query = useQuery({
    queryKey: ["pa", "task-templates"],
    queryFn: paAPI.listTaskTemplates,
    enabled: open,
    staleTime: 10_000,
  });
  const items = useMemo(() => query.data?.items ?? [], [query.data]);
  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["pa", "task-templates"] });
  };
  const save = useMutation({
    mutationFn: (current: TemplateDraft) => {
      const acceptance = current.acceptanceText
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
      const body = {
        name: current.name.trim(),
        instructions: current.instructions.trim(),
        acceptance,
        default_dispatch_mode: current.dispatchMode,
        deliverable_preset: current.deliverablePreset || null,
      };
      return current.id
        ? paAPI.updateTaskTemplate(current.id, body)
        : paAPI.createTaskTemplate(body);
    },
    onSuccess: () => {
      invalidate();
      setDraft(EMPTY_DRAFT);
      setFormError(null);
    },
    onError: (err: Error) => setFormError(err.message),
  });
  const remove = useMutation({
    mutationFn: (id: string) => paAPI.deleteTaskTemplate(id),
    onSuccess: () => {
      invalidate();
      setDraft((current) => (current.id ? EMPTY_DRAFT : current));
      setFormError(null);
    },
    onError: (err: Error) => setFormError(err.message),
  });

  const startEdit = (template: PaTaskTemplate) => {
    setFormError(null);
    setDraft({
      id: template.id,
      name: template.name,
      instructions: template.instructions || "",
      acceptanceText: (template.acceptance || []).join("\n"),
      dispatchMode: template.default_dispatch_mode || "auto",
      deliverablePreset: template.deliverable_preset || "",
    });
  };

  const askRemove = async (template: PaTaskTemplate) => {
    const ok = await confirm({
      title: t("templates.deleteConfirmTitle", { name: template.name }),
      message: t("templates.deleteConfirmMessage"),
      confirmLabel: t("templates.delete"),
      tone: "danger",
    });
    if (ok) remove.mutate(template.id);
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t("templates.title")}
      description={t("templates.desc")}
      width="max-w-2xl"
      footer={
        <div className="flex justify-end">
          <button type="button" className="a-btn a-btn-outline !py-1 text-[12px]" onClick={onClose}>
            {t("templates.close")}
          </button>
        </div>
      }
    >
      <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
        <section className="space-y-2" data-testid="task-template-list">
          <div className="flex items-center justify-between">
            <h3 className="a-section-title">{t("templates.listTitle")}</h3>
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              onClick={() => {
                setDraft(EMPTY_DRAFT);
                setFormError(null);
              }}
            >
              {t("templates.new")}
            </button>
          </div>
          {query.isLoading && (
            <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
          )}
          {query.isError && <ErrorNotice message={(query.error as Error).message} />}
          {query.data && items.length === 0 && (
            <p className="text-[11px] text-ink-subtle">{t("templates.empty")}</p>
          )}
          <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
            {items.map((template) => (
              <li key={template.id} className="flex items-start gap-2 px-2.5 py-2">
                <div className="min-w-0 flex-1">
                  <p className="flex flex-wrap items-center gap-1.5 text-[12px] font-medium text-ink">
                    <span className="truncate">{templateDisplayName(template, t)}</span>
                    {template.builtin && (
                      <span className="rounded-full border border-line-subtle bg-surface-sunken px-1.5 text-[9px] text-ink-subtle">
                        {t("templates.builtin")}
                      </span>
                    )}
                  </p>
                  {template.instructions && (
                    <p className="mt-0.5 line-clamp-2 text-[10px] leading-relaxed text-ink-subtle">
                      {template.instructions}
                    </p>
                  )}
                </div>
                {!template.builtin && (
                  <span className="flex shrink-0 items-center gap-1">
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-1.5 !py-0.5 text-[10px]"
                      onClick={() => startEdit(template)}
                    >
                      {t("templates.edit")}
                    </button>
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-1.5 !py-0.5 text-[10px] text-danger"
                      disabled={remove.isPending}
                      onClick={() => void askRemove(template)}
                    >
                      {t("templates.delete")}
                    </button>
                  </span>
                )}
              </li>
            ))}
          </ul>
          <p className="text-[10px] leading-relaxed text-ink-subtle">
            {t("templates.builtinHint")}
          </p>
        </section>

        <section className="space-y-2.5" data-testid="task-template-form">
          <h3 className="a-section-title">
            {draft.id ? t("templates.editTitle") : t("templates.createTitle")}
          </h3>
          <TextInput
            label={t("templates.name")}
            value={draft.name}
            maxLength={120}
            onChange={(event) => setDraft({ ...draft, name: event.target.value })}
          />
          <TextArea
            label={t("templates.instructions")}
            hint={t("templates.instructionsHint")}
            rows={4}
            value={draft.instructions}
            onChange={(event) => setDraft({ ...draft, instructions: event.target.value })}
          />
          <TextArea
            label={t("templates.acceptance")}
            hint={t("templates.acceptanceHint")}
            rows={2}
            value={draft.acceptanceText}
            onChange={(event) => setDraft({ ...draft, acceptanceText: event.target.value })}
          />
          <Select
            label={t("templates.dispatchMode")}
            value={draft.dispatchMode}
            onChange={(value) =>
              setDraft({ ...draft, dispatchMode: String(value) as PaDispatchMode })
            }
            options={PA_DISPATCH_MODES.map((item) => ({
              value: item.id,
              label: t(item.labelKey as MsgKey),
            }))}
          />
          <details className="rounded-[--radius-md] border border-line-subtle px-2.5 py-2">
            <summary className="cursor-pointer select-none text-[11px] text-ink-muted">
              {t("templates.advanced")}
            </summary>
            <div className="mt-2">
              <Select
                label={t("templates.deliveryPreset")}
                value={draft.deliverablePreset}
                onChange={(value) => setDraft({ ...draft, deliverablePreset: String(value) })}
                options={[
                  { value: "", label: t("templates.deliveryNone") },
                  ...PA_DELIVERY_PRESETS.map((item) => ({
                    value: item.id,
                    label: t(item.labelKey),
                  })),
                ]}
              />
            </div>
          </details>
          {formError && <ErrorNotice message={formError} />}
          <div className="flex flex-wrap justify-end gap-2">
            {draft.id && (
              <button
                type="button"
                className="a-btn a-btn-ghost !py-1 text-[11px]"
                onClick={() => {
                  setDraft(EMPTY_DRAFT);
                  setFormError(null);
                }}
              >
                {t("common.cancel")}
              </button>
            )}
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              disabled={save.isPending || !draft.name.trim()}
              onClick={() => {
                setFormError(null);
                save.mutate(draft);
              }}
            >
              {save.isPending ? t("templates.saving") : t("templates.save")}
            </button>
          </div>
        </section>
      </div>
    </Modal>
  );
}
