import type { MsgKey, TVars } from "../../i18n";
import { approvalArgumentEntries } from "./approvalFormat";

export function ApprovalDetails({
  details,
  t,
}: {
  details: Record<string, unknown>;
  t: (path: MsgKey, vars?: TVars) => string;
}) {
  const entries = approvalArgumentEntries(details.arguments);
  return (
    <div className="mt-2 rounded-[--radius-md] border border-amber-300/50 bg-white/60 px-3 py-2 dark:border-amber-500/20 dark:bg-black/20">
      <div className="text-[11px] font-medium text-ink">
        {t("build.approvalAction")}
        {typeof details.name === "string" && details.name ? (
          <span className="ml-1 font-mono text-[10px] text-ink-subtle">{details.name}</span>
        ) : null}
      </div>
      <div className="mt-1.5 space-y-1">
        {entries.map((entry) => (
          <div key={entry.label} className="text-[11px]">
            <div className="font-mono text-[10px] text-ink-subtle">{entry.label}</div>
            <pre className="mt-0.5 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded-[--radius-sm] bg-surface-sunken px-2 py-1 font-mono text-[10px] text-ink">
              {entry.value}
            </pre>
          </div>
        ))}
      </div>
    </div>
  );
}
