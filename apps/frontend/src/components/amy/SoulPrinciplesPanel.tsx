import type { ReactNode } from "react";
import { useI18n } from "../../i18n/context";
import { StatusBadge } from "../ui";
import type { AmySoulView } from "../../api/amy";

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

function changelogLines(content: string): ReactNode[] {
  return content
    .split("\n")
    .map((raw, index) => {
      const line = raw.trim();
      if (!line || line.startsWith("# ")) return null;
      if (line.startsWith("## ")) {
        return (
          <p key={index} className="mt-1 text-[11px] font-medium text-ink-muted">
            {line.slice(3)}
          </p>
        );
      }
      if (line.startsWith("- ")) {
        return (
          <p key={index} className="pl-3 text-[11px] leading-relaxed text-ink-subtle">
            · {line.slice(2)}
          </p>
        );
      }
      return (
        <p key={index} className="text-[11px] leading-relaxed text-ink-subtle">
          {line}
        </p>
      );
    })
    .filter(Boolean);
}

export function SoulPrinciplesPanel({ data }: { data: AmySoulView }) {
  const { t } = useI18n();
  return (
    <div className="space-y-3 px-4 py-3.5">
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge tone="accent">v{data.version}</StatusBadge>
        <span className="font-mono text-[10px] text-ink-subtle" title={data.sha256}>
          {data.sha256.slice(0, 12)}
        </span>
        <span className="text-[11px] text-ink-subtle">{t("personal.soulReadOnly")}</span>
      </div>
      <div className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2.5">
        {soulLines(data.content)}
      </div>
      <div className="border-t border-line-subtle pt-2.5">
        <p className="text-[11px] font-medium text-ink-subtle">{t("personal.soulChangelog")}</p>
        <div className="mt-1">{changelogLines(data.changelog)}</div>
      </div>
    </div>
  );
}
