import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { personalAPI } from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import { ErrorNotice } from "../chat";
import { StatusBadge, TextArea, TextInput } from "../ui";

const CHARTER_MAX_CHARS = 6000;
const NOTE_MAX_CHARS = 200;

/** 个人宪章：用户自己的目标/价值/边界；与全局 SOUL 分离并次级于安全基线。 */
export function PersonalCharterPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["personal", "charter"],
    queryFn: personalAPI.charter,
  });
  const current = query.data?.charter ?? null;
  const versions = query.data?.versions ?? [];
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);

  const startEditing = () => {
    setDraft(current?.content ?? "");
    setNote("");
    setError(null);
    setEditing(true);
  };
  const cancelEditing = () => {
    setEditing(false);
    setError(null);
    setNote("");
  };
  const reloadLatest = async () => {
    const result = await query.refetch();
    const latest = result.data?.charter ?? null;
    setDraft(latest?.content ?? "");
    setNote("");
    setError(null);
  };
  const save = useMutation({
    mutationFn: () =>
      personalAPI.saveCharter({
        content: draft,
        note,
        base_revision: current?.revision ?? 0,
      }),
    onSuccess: () => {
      setEditing(false);
      setNote("");
      setError(null);
      toast(t("personal.charterSaved"), "success");
      void queryClient.invalidateQueries({ queryKey: ["personal", "charter"] });
    },
    onError: (err: Error) => {
      const message = err.message || t("personal.saveFailed", { msg: "" });
      setError(message);
      toast(t("personal.saveFailed", { msg: message }), "error");
    },
  });

  if (query.isLoading) {
    return <p className="px-4 py-3 text-[11px] text-ink-subtle">{t("common.loading")}</p>;
  }
  if (query.isError) {
    return (
      <div className="px-4 py-3">
        <ErrorNotice
          message={(query.error as Error).message}
          onRetry={() => void query.refetch()}
        />
      </div>
    );
  }

  return (
    <div className="space-y-3 px-4 py-3.5">
      <div className="flex flex-wrap items-center gap-2">
        {current ? (
          <>
            <StatusBadge tone="accent">r{current.revision}</StatusBadge>
            <span className="font-mono text-[10px] text-ink-subtle" title={current.sha256}>
              {current.sha256.slice(0, 12)}
            </span>
          </>
        ) : (
          <StatusBadge tone="neutral">{t("personal.charterUnset")}</StatusBadge>
        )}
        {!editing && (
          <button
            type="button"
            className="a-btn a-btn-outline ml-auto !py-1"
            onClick={startEditing}
          >
            {current ? t("personal.charterEdit") : t("personal.charterCreate")}
          </button>
        )}
      </div>

      <p className="text-[10px] leading-relaxed text-ink-subtle">
        {t("personal.charterScopeHint")}
      </p>

      {editing ? (
        <div className="space-y-3">
          <div>
            <TextArea
              label={t("personal.charterContent")}
              rows={9}
              maxLength={CHARTER_MAX_CHARS}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              className="!text-[12px]"
            />
            <p className="mt-1 text-right text-[10px] text-ink-subtle tnum">
              {draft.length}/{CHARTER_MAX_CHARS}
            </p>
          </div>
          <TextInput
            label={t("personal.charterNote")}
            value={note}
            maxLength={NOTE_MAX_CHARS}
            placeholder={t("personal.charterNotePlaceholder")}
            onChange={(event) => setNote(event.target.value)}
          />
          {error && (
            <div className="space-y-1.5">
              <ErrorNotice message={error} />
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                onClick={() => void reloadLatest()}
              >
                {t("personal.charterReload")}
              </button>
            </div>
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <button
              type="button"
              className="a-btn a-btn-ghost"
              disabled={save.isPending}
              onClick={cancelEditing}
            >
              {t("common.cancel")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-primary"
              disabled={!draft.trim() || save.isPending}
              onClick={() => save.mutate()}
            >
              {save.isPending ? t("personal.charterSaving") : t("personal.charterSave")}
            </button>
          </div>
        </div>
      ) : current ? (
        <div className="whitespace-pre-wrap rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2.5 text-[--text-sm] leading-relaxed text-ink-muted">
          {current.content}
        </div>
      ) : (
        <p className="rounded-[--radius-md] border border-dashed border-line-subtle px-3 py-2.5 text-[11px] leading-relaxed text-ink-subtle">
          {t("personal.charterEmpty")}
        </p>
      )}

      {versions.length > 0 && (
        <div className="border-t border-line-subtle pt-2.5">
          <p className="text-[11px] font-medium text-ink-subtle">
            {t("personal.charterHistory")}
          </p>
          <ul className="mt-1 divide-y divide-line-subtle">
            {versions.map((version) => (
              <li key={version.revision} className="flex flex-wrap items-center gap-2 py-2">
                <StatusBadge tone={version.is_active ? "accent" : "neutral"}>
                  r{version.revision}
                </StatusBadge>
                <span className="min-w-0 flex-1 truncate text-[11px] text-ink-muted">
                  {version.note || t("personal.charterNoNote")}
                </span>
                {version.created_at && (
                  <span className="text-[10px] text-ink-subtle tnum">
                    {version.created_at.slice(0, 10)}
                  </span>
                )}
                {version.is_active && (
                  <span className="text-[11px] text-ink-subtle">
                    {t("personal.charterActive")}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
