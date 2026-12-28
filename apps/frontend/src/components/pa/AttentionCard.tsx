import { useState } from "react";
import type { PaAttention, PaAttentionRespond } from "../../api/pa";
import { useI18n } from "../../i18n/context";
import { paAttentionKindKey } from "../../utils/pa";

interface OptionItem {
  value: string;
  label: string;
}

function normalizeOptions(raw: unknown[]): OptionItem[] {
  return raw
    .map((item) => {
      if (typeof item === "string") return { value: item, label: item };
      if (item && typeof item === "object") {
        const obj = item as Record<string, unknown>;
        const value = String(obj.value ?? obj.label ?? "");
        const label = String(obj.label ?? obj.value ?? "");
        if (value || label) return { value: value || label, label: label || value };
      }
      return null;
    })
    .filter((item): item is OptionItem => item !== null);
}

export function AttentionCard({
  attention,
  busy = false,
  onRespond,
}: {
  attention: PaAttention;
  busy?: boolean;
  onRespond: (body: PaAttentionRespond) => void;
}) {
  const { t } = useI18n();
  const [answer, setAnswer] = useState("");
  const options = normalizeOptions(attention.options ?? []);
  const details = attention.details ?? {};
  const approvalDetails =
    details.details && typeof details.details === "object"
      ? (details.details as Record<string, unknown>)
      : null;
  const isApproval = attention.kind === "approval";
  const isQuestion = attention.kind === "question";

  return (
    <article
      className="a-card border-amber-300/60 p-3.5 dark:border-amber-500/30"
      data-testid="pa-attention-card"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded-[--radius-sm] border border-amber-300/60 px-1.5 py-0.5 text-[10px] text-amber-700 dark:border-amber-500/30 dark:text-amber-300">
          {t(paAttentionKindKey(attention.kind))}
        </span>
        <span className="min-w-0 flex-1 truncate text-[11px] text-ink-subtle">
          {[
            attention.project_name,
            attention.task_title || attention.session_title || attention.task_id || "",
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
      </div>
      <p className="mt-2 whitespace-pre-wrap text-[--text-sm] text-ink">
        {attention.human_action}
      </p>
      {isApproval && approvalDetails && (
        <details className="mt-2 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px] text-ink-muted">
          <summary className="cursor-pointer">
            {String(approvalDetails.name ?? details.toolName ?? "tool")}
          </summary>
          <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words font-mono text-[10px]">
            {JSON.stringify(approvalDetails.arguments ?? approvalDetails, null, 2)}
          </pre>
        </details>
      )}
      {!isApproval && Object.keys(details).length > 0 && !isQuestion && (
        <pre className="mt-2 max-h-32 overflow-auto rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 font-mono text-[10px] text-ink-subtle">
          {JSON.stringify(details, null, 2)}
        </pre>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        {isApproval ? (
          <>
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              disabled={busy}
              onClick={() => onRespond({ outcome: "rejected" })}
            >
              {t("amy.reject")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-danger !py-1 text-[11px]"
              disabled={busy || !approvalDetails}
              onClick={() => onRespond({ outcome: "allowed-once" })}
            >
              {t("amy.allowOnce")}
            </button>
          </>
        ) : (
          <>
            {options.map((option) => (
              <button
                key={option.value}
                type="button"
                className="a-btn a-btn-ghost !py-1 text-[11px]"
                disabled={busy}
                onClick={() =>
                  isQuestion
                    ? onRespond({ option: option.value })
                    : onRespond({ option: option.value })
                }
              >
                {option.label}
              </button>
            ))}
          </>
        )}
        {!isApproval && (
          <div className="flex min-w-[12rem] flex-1 items-center gap-1.5">
            <input
              className="a-input !py-1 text-[11px]"
              placeholder={t("amy.answerPlaceholder")}
              value={answer}
              onChange={(event) => setAnswer(event.target.value)}
            />
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              disabled={busy || !answer.trim()}
              onClick={() => {
                const text = answer.trim();
                if (!text) return;
                onRespond({ answer: text });
                setAnswer("");
              }}
            >
              {t("amy.submitAnswer")}
            </button>
          </div>
        )}
      </div>
    </article>
  );
}
