import type { PaHealthItem } from "../../api/pa";
import { useI18n } from "../../i18n/context";

export function PaHealthBanner({ items }: { items: PaHealthItem[] }) {
  const { t } = useI18n();
  const visible = items.filter((item) => item.status !== "ready");
  if (visible.length === 0) return null;
  return (
    <section
      className="rounded-[--radius-lg] border border-amber-300/60 bg-amber-50/60 px-3 py-2 text-[11px] text-ink-muted dark:border-amber-500/30 dark:bg-amber-950/20"
      data-testid="pa-health-banner"
    >
      <div className="mb-1 font-medium text-ink">{t("isla.healthTitle")}</div>
      <ul className="space-y-1">
        {visible.map((item) => (
          <li key={item.key} className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-mono text-[10px] text-ink-subtle">{item.key}</span>
            <span className="text-ink">{item.detail}</span>
            {item.fix && <span className="text-ink-subtle">↳ {item.fix}</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}
