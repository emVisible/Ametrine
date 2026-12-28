import { useI18n } from "../../i18n/context";
import type { MsgKey } from "../../i18n";
import {
  applyPresetToForm,
  presetFromForm,
  type CapabilityForm,
  type PermissionPreset,
} from "../../utils/buildProjects";

const PRESETS: { key: PermissionPreset; labelKey: MsgKey; descKey: MsgKey }[] = [
  { key: "workspace-write", labelKey: "build.permWorkspaceWrite", descKey: "build.permWorkspaceWriteDesc" },
  { key: "read-only", labelKey: "build.permReadOnly", descKey: "build.permReadOnlyDesc" },
  { key: "danger-full-access", labelKey: "build.permFullAccess", descKey: "build.permFullAccessDesc" },
];

/** 直接映射到 dsh 原生 permission presets，不再自建网络/目录/Git 凭据配置。 */
export function BuildPermissionEditor({
  value,
  onChange,
  disabled = false,
}: {
  value: CapabilityForm;
  onChange: (next: CapabilityForm) => void;
  disabled?: boolean;
}) {
  const { t } = useI18n();
  const selected = presetFromForm(value);

  return (
    <div className="space-y-3">
      <div className="grid gap-2 sm:grid-cols-3">
        {PRESETS.map((item) => {
          const active = selected === item.key;
          return (
            <button
              key={item.key}
              type="button"
              disabled={disabled}
              aria-pressed={active}
              onClick={() => onChange(applyPresetToForm(value, item.key))}
              className={`rounded-[--radius-md] border px-3 py-2 text-left transition-ui ${
                active
                  ? "border-accent-border bg-accent-soft shadow-card"
                  : "border-line-subtle bg-surface hover:border-line-strong hover:bg-surface-sunken"
              } ${disabled ? "opacity-60" : ""}`}
            >
              <span className="block text-[12px] font-medium text-ink">
                {t(item.labelKey)}
              </span>
              <span className="mt-0.5 block text-[10px] leading-relaxed text-ink-subtle">
                {t(item.descKey)}
              </span>
            </button>
          );
        })}
      </div>
      <p className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken/40 px-3 py-2 text-[11px] leading-relaxed text-ink-subtle">
        {t("build.permissionNativeHint")}
      </p>
    </div>
  );
}
