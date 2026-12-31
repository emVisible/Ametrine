import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  personalAPI,
  type PersonalCharterPolicy,
  type PersonalCharterScope,
} from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import { ErrorNotice } from "../chat";
import { StatusBadge, TextArea, TextInput } from "../ui";

const CHARTER_MAX_CHARS = 6000;
const NOTE_MAX_CHARS = 200;
const CHARTER_SCOPES: PersonalCharterScope[] = [
  "pa:agent",
  "build:context",
  "build:project",
];
const DEFAULT_POLICY: PersonalCharterPolicy = {
  delegation_enabled: true,
  allowed_scopes: [...CHARTER_SCOPES],
  max_delegation_ttl_seconds: 7200,
  max_active_delegations_per_agent: 20,
  require_delegation_reason: false,
};
function normalizePolicy(input?: Partial<PersonalCharterPolicy> | null): PersonalCharterPolicy {
  return {
    delegation_enabled: input?.delegation_enabled ?? DEFAULT_POLICY.delegation_enabled,
    allowed_scopes: Array.isArray(input?.allowed_scopes)
      ? CHARTER_SCOPES.filter((scope) => input!.allowed_scopes!.includes(scope))
      : [...DEFAULT_POLICY.allowed_scopes],
    max_delegation_ttl_seconds: Math.min(
      7200,
      Math.max(60, Number(input?.max_delegation_ttl_seconds ?? DEFAULT_POLICY.max_delegation_ttl_seconds)),
    ),
    max_active_delegations_per_agent: Math.min(
      200,
      Math.max(1, Number(input?.max_active_delegations_per_agent ?? DEFAULT_POLICY.max_active_delegations_per_agent)),
    ),
    require_delegation_reason:
      input?.require_delegation_reason ?? DEFAULT_POLICY.require_delegation_reason,
  };
}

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
  const [policy, setPolicy] = useState<PersonalCharterPolicy>(DEFAULT_POLICY);
  const [policyJson, setPolicyJson] = useState(() => JSON.stringify(DEFAULT_POLICY, null, 2));
  const [policyError, setPolicyError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const setPolicyBoth = (next: PersonalCharterPolicy) => {
    setPolicy(next);
    setPolicyJson(JSON.stringify(next, null, 2));
    setPolicyError(null);
  };
  const startEditing = () => {
    const nextPolicy = normalizePolicy(current?.policy);
    setDraft(current?.content ?? "");
    setNote("");
    setPolicyBoth(nextPolicy);
    setError(null);
    setEditing(true);
  };
  const applyPolicyJson = () => {
    try {
      const parsed = JSON.parse(policyJson) as Partial<PersonalCharterPolicy>;
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error(t("personal.charterPolicyJsonInvalid"));
      }
      setPolicyBoth(normalizePolicy(parsed));
    } catch (err) {
      setPolicyError(
        err instanceof Error ? err.message : t("personal.charterPolicyJsonInvalid"),
      );
    }
  };
  const toggleScope = (scope: PersonalCharterScope) => {
    const next = policy.allowed_scopes.includes(scope)
      ? policy.allowed_scopes.filter((item) => item !== scope)
      : CHARTER_SCOPES.filter(
          (item) => item === scope || policy.allowed_scopes.includes(item),
        );
    setPolicyBoth({ ...policy, allowed_scopes: next });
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
        policy,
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
          <div className="space-y-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken p-2.5">
            <p className="text-[11px] font-medium text-ink-muted">
              {t("personal.charterPolicyTitle")}
            </p>
            <label className="flex items-center gap-2 text-[11px] text-ink-muted">
              <input
                type="checkbox"
                checked={policy.delegation_enabled}
                onChange={(event) =>
                  setPolicyBoth({ ...policy, delegation_enabled: event.target.checked })
                }
              />
              {t("personal.charterPolicyEnabled")}
            </label>
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-muted">
              <span>{t("personal.charterPolicyScopes")}</span>
              {CHARTER_SCOPES.map((scope) => (
                <label key={scope} className="flex items-center gap-1 font-mono text-[10px]">
                  <input
                    type="checkbox"
                    checked={policy.allowed_scopes.includes(scope)}
                    onChange={() => toggleScope(scope)}
                  />
                  {scope}
                </label>
              ))}
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="flex flex-col gap-1 text-[11px] text-ink-muted">
                {t("personal.charterPolicyTtl")}
                <input
                  type="number"
                  className="a-input text-[11px]"
                  min={60}
                  max={7200}
                  value={policy.max_delegation_ttl_seconds}
                  onChange={(event) =>
                    setPolicyBoth({
                      ...policy,
                      max_delegation_ttl_seconds: Number(event.target.value),
                    })
                  }
                />
              </label>
              <label className="flex flex-col gap-1 text-[11px] text-ink-muted">
                {t("personal.charterPolicyMaxActive")}
                <input
                  type="number"
                  className="a-input text-[11px]"
                  min={1}
                  max={200}
                  value={policy.max_active_delegations_per_agent}
                  onChange={(event) =>
                    setPolicyBoth({
                      ...policy,
                      max_active_delegations_per_agent: Number(event.target.value),
                    })
                  }
                />
              </label>
            </div>
            <label className="flex items-center gap-2 text-[11px] text-ink-muted">
              <input
                type="checkbox"
                checked={policy.require_delegation_reason}
                onChange={(event) =>
                  setPolicyBoth({
                    ...policy,
                    require_delegation_reason: event.target.checked,
                  })
                }
              />
              {t("personal.charterPolicyRequireReason")}
            </label>
            <div className="space-y-1.5 border-t border-line-subtle pt-2">
              <p className="text-[10px] font-medium text-ink-subtle">
                {t("personal.charterPolicyJson")}
              </p>
              <textarea
                className="a-input min-h-[110px] w-full font-mono text-[10px]"
                value={policyJson}
                onChange={(event) => setPolicyJson(event.target.value)}
                aria-label={t("personal.charterPolicyJson")}
              />
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[10px]"
                onClick={applyPolicyJson}
              >
                {t("personal.charterPolicyImport")}
              </button>
              {policyError && <p className="text-danger">{policyError}</p>}
            </div>
          </div>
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
        <div className="space-y-2">
          <div className="whitespace-pre-wrap rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2.5 text-[--text-sm] leading-relaxed text-ink-muted">
            {current.content}
          </div>
          {(() => {
            const p = normalizePolicy(current.policy);
            return (
              <div className="space-y-1 rounded-[--radius-md] border border-line-subtle bg-surface px-3 py-2 text-[10px] text-ink-subtle">
                <p className="font-medium text-ink-muted">
                  {t("personal.charterPolicySummaryTitle")}
                </p>
                <p>
                  {t(
                    p.delegation_enabled
                      ? "personal.charterPolicyOn"
                      : "personal.charterPolicyOff",
                  )}
                  {" · "}
                  {t("personal.charterPolicyScopesShort")}:{" "}
                  {p.allowed_scopes.length ? p.allowed_scopes.join(", ") : t("personal.charterPolicyNone")}
                </p>
                <p>
                  {t("personal.charterPolicyTtlShort")}: {p.max_delegation_ttl_seconds}s
                  {" · "}
                  {t("personal.charterPolicyMaxActiveShort")}:{" "}
                  {p.max_active_delegations_per_agent}
                  {" · "}
                  {t("personal.charterPolicyReasonShort")}:{" "}
                  {p.require_delegation_reason
                    ? t("personal.charterPolicyYes")
                    : t("personal.charterPolicyNo")}
                </p>
              </div>
            );
          })()}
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
