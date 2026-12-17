import { useI18n } from "../../i18n/context";
import { islaBriefFocus, type IslaBriefCounts, type IslaBriefFocus } from "../../utils/isla";

export function IslaBrief({
  counts,
  dateLabel,
  onSelect,
}: {
  counts: IslaBriefCounts;
  dateLabel: string;
  onSelect: (focus: Exclude<IslaBriefFocus, "quiet">) => void;
}) {
  const { t } = useI18n();
  const focus = islaBriefFocus(counts);
  const summary =
    focus === "pending"
      ? t("isla.briefPending", { n: counts.pending })
      : focus === "active"
        ? t("isla.briefActive", { n: counts.active })
        : focus === "candidates"
          ? t("isla.briefCandidates", { n: counts.candidates })
          : t("isla.briefQuiet");

  const chip = (value: number, urgent: boolean) =>
    `inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3 text-[11px] font-medium transition-colors ${
      urgent
        ? "border-warning-border bg-warning-soft text-warning hover:bg-warning-soft/80"
        : value > 0
          ? "border-accent-border bg-accent-soft text-accent-ink hover:bg-accent-soft-hover"
          : "border-line-subtle bg-surface-sunken text-ink-muted hover:border-line hover:text-ink"
    }`;

  return (
    <section
      aria-label={t("isla.briefKicker", { date: dateLabel })}
      data-testid="isla-brief"
      className="rounded-[--radius-xl] border border-line bg-surface px-4 py-3 shadow-card"
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-[12rem] flex-1">
          <p className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-subtle">
            {t("isla.briefKicker", { date: dateLabel })}
          </p>
          <p className="mt-0.5 text-[--text-sm] font-medium text-ink">{summary}</p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            className={chip(counts.pending, counts.pending > 0)}
            aria-label={t("isla.briefAttentionAria", { n: counts.pending })}
            onClick={() => onSelect("pending")}
          >
            <span
              aria-hidden
              className={`h-1.5 w-1.5 rounded-full ${
                counts.pending > 0 ? "bg-warning" : "bg-ink-subtle/40"
              }`}
            />
            {t("isla.attentionTitle")}
            <span className="tnum font-semibold">{counts.pending}</span>
          </button>
          <button
            type="button"
            className={chip(counts.active, false)}
            aria-label={t("isla.briefActiveAria", { n: counts.active })}
            onClick={() => onSelect("active")}
          >
            <span
              aria-hidden
              className={`h-1.5 w-1.5 rounded-full ${
                counts.active > 0 ? "bg-accent" : "bg-ink-subtle/40"
              }`}
            />
            {t("isla.viewTasks")}
            <span className="tnum font-semibold">{counts.active}</span>
          </button>
          <button
            type="button"
            className={chip(counts.candidates, false)}
            aria-label={t("isla.briefCandidatesAria", { n: counts.candidates })}
            onClick={() => onSelect("candidates")}
          >
            <span
              aria-hidden
              className={`h-1.5 w-1.5 rounded-full ${
                counts.candidates > 0 ? "bg-accent" : "bg-ink-subtle/40"
              }`}
            />
            {t("isla.viewCandidates")}
            <span className="tnum font-semibold">{counts.candidates}</span>
          </button>
        </div>
      </div>
    </section>
  );
}
