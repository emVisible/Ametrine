import type { ComponentType, ReactElement, ReactNode } from "react";
import Svg, { Circle, Path, Rect } from "react-native-svg";

/** 与 Ametrine 桌面端 `icons.tsx` 同源的图标语言：24 网格、描边、圆角端点。 */
export interface IconProps {
  size?: number;
  color?: string;
  strokeWidth?: number;
}

function Icon({
  size = 20,
  color = "#16181d",
  strokeWidth = 1.5,
  children,
}: IconProps & { children: ReactNode }) {
  return (
    <Svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke={color}
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {children}
    </Svg>
  );
}

type IconComponent = ComponentType<IconProps>;

export const InboxIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M4 13.4 6.1 6.5A2 2 0 0 1 8 5h8a2 2 0 0 1 1.9 1.5L20 13.4V17a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z" />
    <Path d="M4 13.4h4.4l1.2 2.2h4.8l1.2-2.2H20" />
  </Icon>
);

export const PlusIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M12 5v14M5 12h14" />
  </Icon>
);

export const TasksIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Rect x="4.5" y="4" width="15" height="16" rx="2.2" />
    <Path d="m7.8 9.1 1.5 1.5 2.6-2.6" />
    <Path d="M14 9.3h2.2" />
    <Path d="m7.8 14.6 1.5 1.5 2.6-2.6" />
    <Path d="M14 14.8h2.2" />
  </Icon>
);

export const SettingsIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M4 7h6M14 7h6M4 17h3M11 17h9" />
    <Circle cx="12" cy="7" r="2.1" />
    <Circle cx="9" cy="17" r="2.1" />
  </Icon>
);

export const ScanIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M4 8.5V6a2 2 0 0 1 2-2h2.5M15.5 4H18a2 2 0 0 1 2 2v2.5M20 15.5V18a2 2 0 0 1-2 2h-2.5M8.5 20H6a2 2 0 0 1-2-2v-2.5" />
    <Rect x="9" y="9" width="6" height="6" rx="1.2" />
  </Icon>
);

export const CheckIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="m5 12.5 4.5 4.5L19 7.5" />
  </Icon>
);

export const CheckCircleIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Circle cx="12" cy="12" r="8.5" />
    <Path d="m8.4 12.2 2.5 2.5 4.7-5" />
  </Icon>
);

export const CloseIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M6 6l12 12M18 6 6 18" />
  </Icon>
);

export const WarningIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M12 4.2 21 19.5H3z" />
    <Path d="M12 10v4.2M12 17.2h.01" />
  </Icon>
);

export const InfoIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Circle cx="12" cy="12" r="8.5" />
    <Path d="M12 11v5.5M12 7.8h.01" />
  </Icon>
);

export const ShieldIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M12 3.2 19 6v5.4c0 4.2-2.9 7.3-7 9.4-4.1-2.1-7-5.2-7-9.4V6z" />
    <Path d="m9 12 2 2 4-4" />
  </Icon>
);

export const FileIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M13.5 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8.5z" />
    <Path d="M13.5 3.5v5h5M8.8 13h6.4M8.8 16.2h4.4" />
  </Icon>
);

export const RefreshIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M20 12a8 8 0 1 1-2.6-5.9" />
    <Path d="M20 4.5V10h-5.5" />
  </Icon>
);

export const StopIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Rect x="6.5" y="6.5" width="11" height="11" rx="1.8" />
  </Icon>
);

export const PlayIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M8 5.5v13l11-6.5z" />
  </Icon>
);

export const SendIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M4.5 12 20 4.5 15.5 20l-4-6z" />
    <Path d="M11.5 14 20 4.5" />
  </Icon>
);

export const SparkIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M12 3.5 13.7 9 19 10.8 13.7 12.6 12 18l-1.7-5.4L5 10.8 10.3 9z" />
    <Path d="M18.5 16.5 19.3 18.8 21.5 19.6 19.3 20.4 18.5 22.5 17.7 20.4 15.5 19.6 17.7 18.8z" />
  </Icon>
);

export const LogoutIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M14 4h4.5A1.5 1.5 0 0 1 20 5.5v13a1.5 1.5 0 0 1-1.5 1.5H14" />
    <Path d="M10 8.5 6.5 12 10 15.5M6.5 12H15" />
  </Icon>
);

export const ChevronRightIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="m9.5 6 6 6-6 6" />
  </Icon>
);

export const ChevronDownIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="m6 9.5 6 6 6-6" />
  </Icon>
);

export const BellIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M6 16.5h12l-1.4-2.1V10a4.6 4.6 0 0 0-9.2 0v4.4z" />
    <Path d="M10 19a2 2 0 0 0 4 0" />
  </Icon>
);

export const BellOffIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M6 16.5h12l-1.4-2.1V10a4.6 4.6 0 0 0-9.2 0v4.4z" />
    <Path d="M10 19a2 2 0 0 0 4 0" />
    <Path d="M4 4l16 16" />
  </Icon>
);

export const ClockIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Circle cx="12" cy="12" r="8.5" />
    <Path d="M12 7.2V12l3.2 2" />
  </Icon>
);

export const KeyIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Circle cx="8" cy="12" r="4.2" />
    <Path d="M12.2 12H20.5M17.5 12v3M20.5 12v2.2" />
  </Icon>
);

export const UserIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Circle cx="12" cy="8" r="3.6" />
    <Path d="M5 19.5a7 7 0 0 1 14 0" />
  </Icon>
);

export const SmartphoneIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Rect x="7" y="3.5" width="10" height="17" rx="2" />
    <Path d="M11 17.3h2" />
  </Icon>
);

export const ServerIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Rect x="4" y="4.5" width="16" height="6" rx="1.5" />
    <Rect x="4" y="13.5" width="16" height="6" rx="1.5" />
    <Circle cx="7.6" cy="7.5" r="0.8" fill={props.color ?? "#16181d"} stroke="none" />
    <Circle cx="7.6" cy="16.5" r="0.8" fill={props.color ?? "#16181d"} stroke="none" />
  </Icon>
);

export const GlobeIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Circle cx="12" cy="12" r="8.5" />
    <Path d="M3.5 12h17M12 3.5c2.4 2.3 3.7 5.2 3.7 8.5s-1.3 6.2-3.7 8.5c-2.4-2.3-3.7-5.2-3.7-8.5s1.3-6.2 3.7-8.5z" />
  </Icon>
);

export const HelpCircleIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Circle cx="12" cy="12" r="8.5" />
    <Path d="M9.6 9.4a2.5 2.5 0 1 1 3.7 2.2c-.9.6-1.3 1-1.3 2" />
    <Path d="M12 16.6h.01" />
  </Icon>
);

export const EyeIcon: IconComponent = (props) => (
  <Icon {...props}>
    <Path d="M2.8 12s3.3-5.5 9.2-5.5 9.2 5.5 9.2 5.5-3.3 5.5-9.2 5.5S2.8 12 2.8 12z" />
    <Circle cx="12" cy="12" r="2.6" />
  </Icon>
);

/** 注意力类型 → 卡片徽标图标；未知类型回退到通用铃铛。 */
export function renderAttentionKindIcon(
  kind: string | null | undefined,
  props: IconProps,
): ReactElement {
  switch (kind || "") {
    case "question":
      return <HelpCircleIcon {...props} />;
    case "approval":
      return <ShieldIcon {...props} />;
    case "review":
      return <EyeIcon {...props} />;
    case "blocked":
      return <WarningIcon {...props} />;
    case "failed":
      return <CloseIcon {...props} />;
    case "proactive_candidate":
      return <SparkIcon {...props} />;
    default:
      return <BellIcon {...props} />;
  }
}
