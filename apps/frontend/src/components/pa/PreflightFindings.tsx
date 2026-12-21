import type { PaPreflight } from "../../api/pa";
import { useI18n } from "../../i18n/context";

/** 交付前检查失败项：只在有发现时出现；可显式忽略（由调用方带上 override 原因）。 */
export function PreflightFindings({
  preflight,
  busy = false,
  onWaive,
}: {
  preflight?: PaPreflight | null;
  busy?: boolean;
  onWaive?: () => void;
}) {
  const { t } = useI18n();
  if (!preflight || preflight.ok) return null;
  const findings = preflight.findings ?? [];
  if (findings.length === 0) return null;
  return (
    <div
      className="mt-2 rounded-[--radius-md] border border-warning-border bg-warning-soft/60 px-2.5 py-2"
      data-testid="pa-preflight-findings"
    >
      <p className="text-[11px] font-medium text-warning">
        {t("amy.preflightFailedTitle")}
      </p>
      <ul className="mt-1 space-y-0.5 text-[10px] leading-relaxed text-ink-muted">
        {findings.map((item, index) => (
          <li key={`${item.code}-${index}`}>· {item.message}</li>
        ))}
      </ul>
      {onWaive && (
        <button
          type="button"
          className="a-btn a-btn-outline mt-1.5 !py-0.5 text-[10px]"
          disabled={busy}
          onClick={onWaive}
        >
          {t("amy.preflightOverride")}
        </button>
      )}
    </div>
  );
}
