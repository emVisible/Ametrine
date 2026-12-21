import { useState, type FormEvent } from "react";
import type { MobileAttention, MobileAttentionRespondBody } from "../api/mobile";
import { useI18n } from "../i18n/context";
import {
  attentionKindKey,
  attentionOptions,
  formatLocalTime,
} from "./helpers";

export function AttentionCard({
  attention,
  busy = false,
  onRespond,
}: {
  attention: MobileAttention;
  busy?: boolean;
  onRespond: (body: MobileAttentionRespondBody) => void;
}) {
  const { t } = useI18n();
  const [answer, setAnswer] = useState("");
  const options = attentionOptions(attention);
  const isApproval = attention.kind === "approval";
  const created = formatLocalTime(attention.created_at);

  const submitAnswer = (event: FormEvent) => {
    event.preventDefault();
    const text = answer.trim();
    if (!text || busy) return;
    onRespond({ answer: text });
  };

  return (
    <article
      className="a-card space-y-2.5 p-3.5"
      data-testid="mobile-attention-card"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="a-badge border-accent/40 bg-accent-soft text-accent-ink">
          {t(attentionKindKey(attention.kind))}
        </span>
        {attention.task_title && (
          <span className="min-w-0 flex-1 truncate text-[11px] text-ink-subtle">
            {attention.task_title}
          </span>
        )}
        {created && (
          <span className="shrink-0 text-[10px] text-ink-subtle">{created}</span>
        )}
      </div>
      <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-ink">
        {attention.human_action}
      </p>

      {isApproval ? (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className="a-btn a-btn-primary min-h-[44px] flex-1 justify-center"
            disabled={busy}
            onClick={() => onRespond({ outcome: "allowed-once" })}
          >
            {t("mobile.allowOnce")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-outline min-h-[44px] flex-1 justify-center text-danger"
            disabled={busy}
            onClick={() => onRespond({ outcome: "rejected" })}
          >
            {t("mobile.reject")}
          </button>
        </div>
      ) : (
        <>
          {options.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {options.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  className="a-btn a-btn-outline min-h-[44px]"
                  disabled={busy}
                  onClick={() => onRespond({ option: option.value })}
                >
                  {option.label}
                </button>
              ))}
            </div>
          )}
          <form className="flex items-end gap-2" onSubmit={submitAnswer}>
            <input
              className="a-input min-h-[44px] flex-1"
              value={answer}
              onChange={(event) => setAnswer(event.target.value)}
              placeholder={t("mobile.answerPlaceholder")}
              aria-label={t("mobile.answerPlaceholder")}
              maxLength={4000}
            />
            <button
              type="submit"
              className="a-btn a-btn-primary min-h-[44px] shrink-0 justify-center"
              disabled={busy || !answer.trim()}
            >
              {t("mobile.sendAnswer")}
            </button>
          </form>
        </>
      )}
    </article>
  );
}
