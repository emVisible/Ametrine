import { useState, type ReactNode } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { amyAPI } from "../../api/amy";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import { StatusBadge, TextArea, TextInput } from "../ui";
import type { AmySoulPreview, AmySoulView } from "../../api/amy";

const SOUL_MAX_CHARS = 12000;
const NOTE_MAX_CHARS = 200;

function soulLines(content: string): ReactNode[] {
  const out: ReactNode[] = [];
  content.split("\n").forEach((raw, index) => {
    const line = raw.trim();
    if (!line || line.startsWith("# ")) return;
    if (line.startsWith("## ")) {
      out.push(
        <p key={index} className="mt-3 text-[12px] font-semibold text-ink first:mt-0">
          {line.slice(3)}
        </p>,
      );
      return;
    }
    if (line.startsWith("- ")) {
      out.push(
        <p key={index} className="pl-3 text-[--text-sm] leading-relaxed text-ink-muted">
          · {line.slice(2)}
        </p>,
      );
      return;
    }
    out.push(
      <p key={index} className="text-[--text-sm] leading-relaxed text-ink-muted">
        {line}
      </p>,
    );
  });
  return out;
}

export function SoulPrinciplesPanel({
  data,
  canEdit,
}: {
  data: AmySoulView;
  canEdit: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(data.content);
  const [note, setNote] = useState("");
  const [preview, setPreview] = useState<AmySoulPreview | null>(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["amy", "soul"] });
  const cancel = () => {
    setEditing(false);
    setDraft(data.content);
    setNote("");
    setPreview(null);
  };
  const start = () => {
    setDraft(data.content);
    setNote("");
    setPreview(null);
    setEditing(true);
  };
  const previewMut = useMutation({
    mutationFn: () => amyAPI.previewSoul(draft),
    onSuccess: setPreview,
    onError: (e: Error) => toast(t("personal.saveFailed", { msg: e.message }), "error"),
  });
  const saveMut = useMutation({
    mutationFn: () =>
      amyAPI.createSoulVersion({ content: draft, note, base_version: data.version }),
    onSuccess: () => {
      toast(t("personal.soulSaved"), "success");
      setEditing(false);
      setPreview(null);
      void refresh();
    },
    onError: (e: Error) => toast(t("personal.saveFailed", { msg: e.message }), "error"),
  });
  const rollbackMut = useMutation({
    mutationFn: (version: string) =>
      amyAPI.rollbackSoul({ version, base_version: data.version, note: "" }),
    onSuccess: () => {
      toast(t("personal.soulRolledBack"), "success");
      setEditing(false);
      void refresh();
    },
    onError: (e: Error) => toast(t("personal.saveFailed", { msg: e.message }), "error"),
  });

  return (
    <div className="space-y-3 px-4 py-3.5">
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge tone="accent">v{data.version}</StatusBadge>
        <span className="font-mono text-[10px] text-ink-subtle" title={data.sha256}>
          {data.sha256.slice(0, 12)}
        </span>
        {!canEdit && <span className="text-[11px] text-ink-subtle">{t("personal.soulReadOnly")}</span>}
        {canEdit && !editing && (
          <button type="button" className="a-btn a-btn-outline ml-auto !py-1" onClick={start}>
            {t("personal.soulEdit")}
          </button>
        )}
      </div>

      {editing ? (
        <div className="space-y-3">
          <div>
            <TextArea
              label={t("personal.soulContent")}
              rows={14}
              maxLength={SOUL_MAX_CHARS}
              value={draft}
              onChange={(e) => {
                setDraft(e.target.value);
                setPreview(null);
              }}
              className="font-mono !text-[12px]"
            />
            <p className="mt-1 text-right text-[10px] text-ink-subtle tnum">
              {draft.length}/{SOUL_MAX_CHARS}
            </p>
          </div>
          <TextInput
            label={t("personal.soulNote")}
            value={note}
            maxLength={NOTE_MAX_CHARS}
            placeholder={t("personal.soulNotePlaceholder")}
            onChange={(e) => setNote(e.target.value)}
          />
          {preview && (
            <div>
              <p className="mb-1 text-[11px] font-medium text-ink-subtle">
                {t("personal.soulPreview")}
              </p>
              {preview.changed ? (
                <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-[--radius-md] border border-line-subtle bg-surface-sunken p-3 text-[11px] leading-relaxed text-ink-muted">
                  {preview.diff}
                </pre>
              ) : (
                <p className="text-[11px] text-ink-subtle">{t("personal.soulPreviewEmpty")}</p>
              )}
            </div>
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <button type="button" className="a-btn a-btn-ghost" onClick={cancel}>
              {t("common.cancel")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-outline"
              disabled={!draft.trim() || previewMut.isPending}
              onClick={() => previewMut.mutate()}
            >
              {previewMut.isPending ? t("personal.soulPreviewing") : t("personal.soulPreview")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-primary"
              disabled={!draft.trim() || saveMut.isPending}
              onClick={() => saveMut.mutate()}
            >
              {saveMut.isPending ? t("personal.soulSaving") : t("personal.soulSave")}
            </button>
          </div>
        </div>
      ) : (
        <>
          <div className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2.5">
            {soulLines(data.content)}
          </div>
          <div className="border-t border-line-subtle pt-2.5">
            <p className="text-[11px] font-medium text-ink-subtle">{t("personal.soulHistory")}</p>
            <ul className="mt-1 divide-y divide-line-subtle">
              {data.versions.map((version) => (
                <li key={version.version} className="flex flex-wrap items-center gap-2 py-2">
                  <StatusBadge tone={version.is_active ? "accent" : "neutral"}>
                    v{version.version}
                  </StatusBadge>
                  <span className="min-w-0 flex-1 truncate text-[11px] text-ink-muted">
                    {version.note || t("personal.soulNoNote")}
                  </span>
                  {version.created_at && (
                    <span className="text-[10px] text-ink-subtle tnum">
                      {version.created_at.slice(0, 10)}
                    </span>
                  )}
                  {version.is_active ? (
                    <span className="text-[11px] text-ink-subtle">{t("personal.soulActive")}</span>
                  ) : canEdit ? (
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                      disabled={rollbackMut.isPending}
                      onClick={() => rollbackMut.mutate(version.version)}
                    >
                      {t("personal.soulRollback")}
                    </button>
                  ) : null}
                </li>
              ))}
            </ul>
          </div>
        </>
      )}
    </div>
  );
}
