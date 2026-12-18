import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "../../api/client";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import type { User } from "../../types/user";
import {
  compactResponsePreferences,
  EXTRA_MAX_CHARS,
  readResponsePreferences,
  type ResponsePreferences,
} from "../../utils/responsePreferences";
import { InfoIcon } from "../icons";
import { Select, TextArea } from "../ui";

export function ResponsePreferencesPanel({ user }: { user: User }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [prefs, setPrefs] = useState<ResponsePreferences>(() => readResponsePreferences(user));

  const save = useMutation({
    mutationFn: () => {
      const basePreferences =
        user.preferences && typeof user.preferences === "object"
          ? user.preferences
          : {};
      const body: Record<string, unknown> = {
        preferences: {
          ...basePreferences,
          response: compactResponsePreferences(prefs),
        },
      };
      // 迁移旧的 system_prompt：确认保存后清空旧列，运行时不再读取它。
      if (user.system_prompt) body.system_prompt = null;
      return apiClient(`/user/${user.id}`, { method: "PATCH", body });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["user", user.id] });
      queryClient.invalidateQueries({ queryKey: ["currentUser"] });
      toast(t("personal.prefSaved"), "success");
    },
    onError: (e: Error) => toast(t("personal.saveFailed", { msg: e.message }), "error"),
  });

  const set = <K extends keyof ResponsePreferences>(
    key: K,
    value: ResponsePreferences[K],
  ) => setPrefs((prev) => ({ ...prev, [key]: value }));
  const unset = { value: "", label: t("personal.prefUnset") };

  return (
    <div className="space-y-3.5 px-4 py-3.5">
      <div className="grid gap-3 sm:grid-cols-2">
        <Select
          label={t("personal.prefLanguage")}
          value={prefs.language}
          onChange={(v) => set("language", v as ResponsePreferences["language"])}
          options={[
            unset,
            { value: "zh", label: t("personal.prefLanguageZh") },
            { value: "en", label: t("personal.prefLanguageEn") },
          ]}
          className="w-full"
        />
        <Select
          label={t("personal.prefLength")}
          value={prefs.length}
          onChange={(v) => set("length", v as ResponsePreferences["length"])}
          options={[
            unset,
            { value: "concise", label: t("personal.prefLengthConcise") },
            { value: "balanced", label: t("personal.prefLengthBalanced") },
            { value: "detailed", label: t("personal.prefLengthDetailed") },
          ]}
          className="w-full"
        />
        <Select
          label={t("personal.prefFormat")}
          value={prefs.format}
          onChange={(v) => set("format", v as ResponsePreferences["format"])}
          options={[
            unset,
            { value: "prose", label: t("personal.prefFormatProse") },
            { value: "bullets", label: t("personal.prefFormatBullets") },
            { value: "mixed", label: t("personal.prefFormatMixed") },
          ]}
          className="w-full"
        />
        <Select
          label={t("personal.prefClarify")}
          value={prefs.clarify}
          onChange={(v) => set("clarify", v as ResponsePreferences["clarify"])}
          options={[
            unset,
            { value: "ask", label: t("personal.prefClarifyAsk") },
            { value: "direct", label: t("personal.prefClarifyDirect") },
          ]}
          className="w-full"
        />
      </div>
      <div>
        <TextArea
          label={t("personal.prefExtra")}
          hint={t("personal.prefExtraHint")}
          rows={3}
          maxLength={EXTRA_MAX_CHARS}
          value={prefs.extra}
          onChange={(e) => set("extra", e.target.value)}
          placeholder={t("personal.prefPlaceholder")}
        />
        <p className="mt-1 text-right text-[10px] text-ink-subtle tnum">
          {prefs.extra.length}/{EXTRA_MAX_CHARS}
        </p>
      </div>
      <p className="flex items-start gap-1.5 text-[11px] leading-relaxed text-ink-subtle">
        <InfoIcon className="mt-0.5 h-3 w-3 shrink-0" />
        {t("personal.prefNote")}
      </p>
      <div className="flex justify-end">
        <button
          type="button"
          onClick={() => save.mutate()}
          disabled={save.isPending}
          className="a-btn a-btn-primary"
        >
          {save.isPending ? t("common.saving") : t("personal.prefSave")}
        </button>
      </div>
    </div>
  );
}
