import amyLogo from "../../assets/amy-logo.svg";
import { companionColorHex, isAmyCompanion } from "../../utils/companion";

type CompanionLike = {
  id?: string;
  name?: string;
  color?: string | null;
  is_default?: boolean;
};

const SIZES = {
  xs: { box: "h-5 w-5", logo: "h-3 w-3", text: "text-[9px]" },
  sm: { box: "h-6 w-6", logo: "h-4 w-4", text: "text-[10px]" },
  md: { box: "h-7 w-7", logo: "h-[18px] w-[18px]", text: "text-[11px]" },
  lg: { box: "h-8 w-8", logo: "h-5 w-5", text: "text-[13px]" },
  xl: { box: "h-14 w-14", logo: "h-9 w-9", text: "text-[20px]" },
} as const;

export type CompanionAvatarSize = keyof typeof SIZES;

/** 统一角色头像：Amy 始终用原始标记，其他陪伴角色用主题色首字母。 */
export function CompanionAvatar({
  companion,
  size = "md",
  className = "",
  ringClassName = "ring-line-subtle",
}: {
  companion?: CompanionLike | null;
  size?: CompanionAvatarSize;
  className?: string;
  ringClassName?: string;
}) {
  const dims = SIZES[size];
  if (isAmyCompanion(companion)) {
    return (
      <span
        aria-hidden
        className={`flex ${dims.box} shrink-0 items-center justify-center rounded-full bg-surface ring-1 ${ringClassName} ${className}`}
      >
        <img src={amyLogo} alt="" className={`${dims.logo} dark:invert`} />
      </span>
    );
  }
  const label = (companion?.name || companion?.id || "?").trim();
  return (
    <span
      aria-hidden
      className={`flex ${dims.box} shrink-0 items-center justify-center rounded-full font-semibold text-white ${dims.text} ${className}`}
      style={{ backgroundColor: companionColorHex(companion?.color) }}
    >
      {label.slice(0, 1).toUpperCase()}
    </span>
  );
}
