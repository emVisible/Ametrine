// src/pages/Profile.tsx
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCurrentUser } from "../hooks/useAuth";
import { apiClient } from "../api/client";
import useAuthStore from "../stores/useAuthStore";
import { intlLocale } from "../i18n";
import { roleKeyOf } from "../utils/roles";
import {
  InfoRow,
  Loading,
  PageHeader,
  Panel,
  Select,
  StatusBadge,
  TextArea,
  TextInput,
} from "../components/ui";
import { InfoIcon } from "../components/icons";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { User } from "../types/user";
import {
  compactResponsePreferences,
  EMPTY_RESPONSE_PREFERENCES,
  EXTRA_MAX_CHARS,
  readResponsePreferences,
  type ResponsePreferences,
} from "../utils/responsePreferences";

function UsageMeter({
  label,
  value,
  limit,
}: {
  label: string;
  value: number;
  limit?: number;
}) {
  const { t } = useI18n();
  const percent = limit ? Math.min(100, Math.round((value / limit) * 100)) : null;
  return (
    <div className="px-4 py-3">
      <p className="text-[11px] text-ink-subtle">{label}</p>
      <p className="mt-0.5 text-[--text-lg] font-semibold text-ink tnum">
        {value.toLocaleString(intlLocale())}
      </p>
      {limit ? (
        <>
          <div className="mt-2 h-[3px] overflow-hidden rounded-full bg-surface-sunken">
            <div
              className={`h-full rounded-full ${
                percent && percent >= 90 ? "bg-danger" : "bg-accent"
              }`}
              style={{ width: `${percent ?? 0}%` }}
            />
          </div>
          <p className="mt-1 text-[10px] text-ink-subtle tnum">
            {t("profile.limitPercent", {
              limit: limit.toLocaleString(intlLocale()),
              percent: percent ?? 0,
            })}
          </p>
        </>
      ) : (
        <p className="mt-1 text-[10px] text-ink-subtle">{t("profile.cumulative")}</p>
      )}
    </div>
  );
}

function PreferenceSummary({ prefs }: { prefs: ResponsePreferences }) {
  const { t } = useI18n();
  const items: { key: string; label: string; value: string }[] = [];
  if (prefs.language) {
    items.push({
      key: "language",
      label: t("profile.prefLanguage"),
      value: t(
        prefs.language === "zh" ? "profile.prefLanguageZh" : "profile.prefLanguageEn",
      ),
    });
  }
  if (prefs.length) {
    const key =
      prefs.length === "concise"
        ? "profile.prefLengthConcise"
        : prefs.length === "detailed"
          ? "profile.prefLengthDetailed"
          : "profile.prefLengthBalanced";
    items.push({ key: "length", label: t("profile.prefLength"), value: t(key) });
  }
  if (prefs.format) {
    const key =
      prefs.format === "prose"
        ? "profile.prefFormatProse"
        : prefs.format === "bullets"
          ? "profile.prefFormatBullets"
          : "profile.prefFormatMixed";
    items.push({ key: "format", label: t("profile.prefFormat"), value: t(key) });
  }
  if (prefs.clarify) {
    items.push({
      key: "clarify",
      label: t("profile.prefClarify"),
      value: t(
        prefs.clarify === "ask" ? "profile.prefClarifyAsk" : "profile.prefClarifyDirect",
      ),
    });
  }
  if (!items.length && !prefs.extra.trim()) {
    return <p className="text-[--text-sm] text-ink-subtle">{t("profile.promptEmpty")}</p>;
  }
  return (
    <div className="space-y-2.5">
      {items.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {items.map((item) => (
            <StatusBadge key={item.key} tone="neutral">
              {item.label}: {item.value}
            </StatusBadge>
          ))}
        </div>
      )}
      {prefs.extra.trim() && (
        <p className="whitespace-pre-wrap rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2.5 text-[--text-sm] leading-relaxed text-ink">
          {prefs.extra}
        </p>
      )}
    </div>
  );
}

function PreferenceEditor({
  prefs,
  onChange,
}: {
  prefs: ResponsePreferences;
  onChange: (next: ResponsePreferences) => void;
}) {
  const { t } = useI18n();
  const set = <K extends keyof ResponsePreferences>(
    key: K,
    value: ResponsePreferences[K],
  ) => onChange({ ...prefs, [key]: value });
  const unset = { value: "", label: t("profile.prefUnset") };
  return (
    <div className="space-y-3.5">
      <div className="grid gap-3 sm:grid-cols-2">
        <Select
          label={t("profile.prefLanguage")}
          value={prefs.language}
          onChange={(v) => set("language", v as ResponsePreferences["language"])}
          options={[
            unset,
            { value: "zh", label: t("profile.prefLanguageZh") },
            { value: "en", label: t("profile.prefLanguageEn") },
          ]}
          className="w-full"
        />
        <Select
          label={t("profile.prefLength")}
          value={prefs.length}
          onChange={(v) => set("length", v as ResponsePreferences["length"])}
          options={[
            unset,
            { value: "concise", label: t("profile.prefLengthConcise") },
            { value: "balanced", label: t("profile.prefLengthBalanced") },
            { value: "detailed", label: t("profile.prefLengthDetailed") },
          ]}
          className="w-full"
        />
        <Select
          label={t("profile.prefFormat")}
          value={prefs.format}
          onChange={(v) => set("format", v as ResponsePreferences["format"])}
          options={[
            unset,
            { value: "prose", label: t("profile.prefFormatProse") },
            { value: "bullets", label: t("profile.prefFormatBullets") },
            { value: "mixed", label: t("profile.prefFormatMixed") },
          ]}
          className="w-full"
        />
        <Select
          label={t("profile.prefClarify")}
          value={prefs.clarify}
          onChange={(v) => set("clarify", v as ResponsePreferences["clarify"])}
          options={[
            unset,
            { value: "ask", label: t("profile.prefClarifyAsk") },
            { value: "direct", label: t("profile.prefClarifyDirect") },
          ]}
          className="w-full"
        />
      </div>
      <div>
        <TextArea
          label={t("profile.prefExtra")}
          hint={t("profile.prefExtraHint")}
          rows={3}
          maxLength={EXTRA_MAX_CHARS}
          value={prefs.extra}
          onChange={(e) => set("extra", e.target.value)}
          placeholder={t("profile.promptPlaceholder")}
        />
        <p className="mt-1 text-right text-[10px] text-ink-subtle tnum">
          {prefs.extra.length}/{EXTRA_MAX_CHARS}
        </p>
      </div>
      <p className="flex items-start gap-1.5 text-[11px] leading-relaxed text-ink-subtle">
        <InfoIcon className="mt-0.5 h-3 w-3 shrink-0" />
        {t("profile.prefNote")}
      </p>
    </div>
  );
}

export default function ProfilePage() {
  const { data: currentUser } = useCurrentUser();
  const { t } = useI18n();
  // 角色文案表在 utils/roles 里只有一份：这里曾经复制过一个 Record<number, string>，
  // 两份表会各自漂移，而漂移的表征是界面上出现裸键名。
  const roleLabel = (roleId?: number) => t(roleKeyOf(roleId ?? 1));
  const storedUser = useAuthStore((s) => s.user);
  const token = useAuthStore((s) => s.token);
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<{
    name: string;
    email: string;
    response: ResponsePreferences;
  }>({ name: "", email: "", response: { ...EMPTY_RESPONSE_PREFERENCES } });

  const { data: user, isLoading } = useQuery({
    queryKey: ["user", storedUser?.id],
    queryFn: () => apiClient<User>(`/user/${storedUser?.id}`),
    enabled: !!storedUser?.id && !!token,
  });

  // 进入编辑态时才播种表单，而不是用 effect 把服务端数据同步进 state
  const startEditing = () => {
    if (user)
      setForm({
        name: user.name ?? "",
        email: user.email ?? "",
        response: readResponsePreferences(user),
      });
    setEditing(true);
  };

  const save = useMutation({
    mutationFn: () => {
      const basePreferences =
        user?.preferences && typeof user.preferences === "object"
          ? user.preferences
          : {};
      const body: Record<string, unknown> = {
        name: form.name,
        preferences: {
          ...basePreferences,
          response: compactResponsePreferences(form.response),
        },
      };
      // 未改邮箱就不回传：历史账号可能留着本地测试邮箱（如 thawn@localhost），
      // 回传会被 EmailStr 拒绝，导致只改偏好也保存失败。
      const email = form.email.trim();
      if (email !== (user?.email ?? "")) body.email = email || null;
      // 迁移旧的 system_prompt：确认保存后清空旧列，运行时不再读取它。
      if (user?.system_prompt) body.system_prompt = null;
      return apiClient(`/user/${user?.id}`, { method: "PATCH", body });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["user", user?.id] });
      queryClient.invalidateQueries({ queryKey: ["currentUser"] });
      setEditing(false);
      toast(t("profile.saved"), "success");
    },
    onError: (e: Error) => toast(t("common.saveFailed", { msg: e.message }), "error"),
  });

  if (isLoading)
    return (
      <div className="mx-auto w-full max-w-[48rem] px-4 py-6 md:px-8">
        <Loading label={t("profile.loading")} />
      </div>
    );

  const responsePrefs = user
    ? readResponsePreferences(user)
    : { ...EMPTY_RESPONSE_PREFERENCES };

  return (
    <div className="mx-auto w-full max-w-[48rem] px-4 py-6 md:px-8">
      <PageHeader
        title={t("page.profile")}
        description={t("profile.pageDesc")}
        actions={
          editing ? (
            <>
              <button
                type="button"
                className="a-btn a-btn-ghost"
                onClick={() => setEditing(false)}
              >
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="a-btn a-btn-primary"
                disabled={save.isPending || !form.name.trim()}
                onClick={() => save.mutate()}
              >
                {save.isPending ? t("common.saving") : t("common.save")}
              </button>
            </>
          ) : (
            <button
              type="button"
              className="a-btn a-btn-outline"
              onClick={startEditing}
            >
              {t("profile.edit")}
            </button>
          )
        }
      />

      <div className="space-y-5">
        <Panel title={t("common.basicInfo")} bodyClass="divide-y divide-line-subtle px-4">
          {editing ? (
            <div className="space-y-3.5 py-3.5">
              <TextInput
                label={t("auth.username")}
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
              <TextInput
                label={t("auth.email")}
                type="email"
                optional={t("auth.optionalField")}
                value={form.email}
                onChange={(e) => setForm({ ...form, email: e.target.value })}
              />
            </div>
          ) : (
            <>
              <InfoRow label={t("auth.username")} value={user?.name ?? "—"} />
              <InfoRow
                label={t("auth.email")}
                value={user?.email || t("profile.notSet")}
              />
              <InfoRow
                label={t("common.role")}
                value={
                  <StatusBadge
                    tone={user?.role_id === 3 ? "accent" : user?.role_id === 2 ? "success" : "neutral"}
                  >
                    {roleLabel(user?.role_id)}
                  </StatusBadge>
                }
              />
              <InfoRow
                label={t("common.accountStatus")}
                value={
                  user?.is_active ? (
                    <StatusBadge tone="success" dot>
                      {t("common.active")}
                    </StatusBadge>
                  ) : (
                    <StatusBadge tone="danger">{t("common.disabled")}</StatusBadge>
                  )
                }
              />
              <InfoRow
                label={t("common.registeredAt")}
                value={<span className="tnum">{user?.created_at?.slice(0, 10) || "—"}</span>}
              />
              <InfoRow
                label={t("common.lastLogin")}
                value={<span className="tnum">{user?.last_login_at?.slice(0, 10) || t("common.neverLoggedIn")}</span>}
              />
            </>
          )}
        </Panel>

        <Panel title={t("profile.permissions")} bodyClass="px-4 py-3.5">
          {currentUser?.permissions?.length ? (
            <div className="flex flex-wrap gap-1.5">
              {currentUser.permissions.map((perm) => (
                <StatusBadge key={perm} tone="accent">
                  {perm}
                </StatusBadge>
              ))}
            </div>
          ) : (
            <p className="text-[--text-sm] text-ink-subtle">
              {t("profile.permissionsEmpty")}
            </p>
          )}
        </Panel>

        <Panel
          title={t("profile.usage")}
          description={t("profile.usageDesc")}
          bodyClass="grid grid-cols-2 divide-x divide-line-subtle md:grid-cols-4"
        >
          <UsageMeter
            label={t("profile.today")}
            value={user?.daily_token_used ?? 0}
            limit={user?.daily_token_limit}
          />
          <UsageMeter
            label={t("profile.thisMonth")}
            value={user?.monthly_token_used ?? 0}
            limit={user?.monthly_token_limit}
          />
          <UsageMeter label={t("profile.cumulative")} value={user?.total_token_used ?? 0} />
          <UsageMeter
            label={t("profile.dailyLimit")}
            value={user?.daily_token_limit ?? 0}
          />
        </Panel>

        <Panel
          title={t("profile.prompt")}
          description={t("profile.promptDesc")}
          bodyClass="px-4 py-3.5"
        >
          {editing ? (
            <PreferenceEditor
              prefs={form.response}
              onChange={(response) => setForm({ ...form, response })}
            />
          ) : (
            <PreferenceSummary prefs={responsePrefs} />
          )}
        </Panel>
      </div>
    </div>
  );
}
